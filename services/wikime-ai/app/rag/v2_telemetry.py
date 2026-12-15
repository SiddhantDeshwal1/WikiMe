"""Phase 11 Stage 11.2 observability, redaction, lane capacity isolation, and worker metrics."""

from __future__ import annotations

import contextlib
import json
import logging
import math
import uuid
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.nvidia.lanes import (
    ProviderLane,
    ProviderLaneLimiter,
    get_active_provider_lane,
    use_provider_lane,
)

logger = logging.getLogger(__name__)

UsageSource = Literal["provider", "estimated", "mixed"]
SingleCallUsageSource = Literal["provider", "estimated"]
TokenUsageStage = Literal[
    "classifier",
    "conversational",
    "general",
    "planner",
    "contextualizer",
    "assessor",
    "corrective_retrieval",
    "composer",
    "verifier",
    "repair",
    "answer",
]

TOKEN_USAGE_STAGES: tuple[str, ...] = (
    "classifier",
    "conversational",
    "general",
    "planner",
    "contextualizer",
    "assessor",
    "corrective_retrieval",
    "composer",
    "verifier",
    "repair",
    "answer",
)

ALLOWED_DIAGNOSTIC_FIELDS: frozenset[str] = frozenset(
    {
        "stage_durations_ms",
        "model_versions",
        "prompt_versions",
        "candidate_counts",
        "coverage",
        "build_ids",
        "repair_counts",
        "error_code",
        "request_id",
        "workspace_id",
        "user_id",
        "pipeline_version",
    }
)

ALLOWED_COVERAGE_FIELDS: frozenset[str] = frozenset(
    {
        "covered_subquestions",
        "total_subquestions",
        "outcome",
    }
)

SENSITIVE_DIAGNOSTIC_KEYS: frozenset[str] = frozenset(
    {
        "text",
        "prompt",
        "prompts",
        "message",
        "messages",
        "draft",
        "prose",
        "raw_text",
        "extracted_text",
        "excerpt",
        "snippet",
        "query",
        "queries",
        "question",
        "questions",
        "reasoning",
        "thought",
        "thoughts",
        "chunk_text",
        "exact_text",
        "content",
        "note",
        "notes",
        "body",
        "answer",
        "secret",
        "token",
        "api_key",
        "password",
        "authorization",
    }
)

_DEFAULT_STAGE_LATENCY_WINDOW = 1000


def _normalize_id(value: str | uuid.UUID | None) -> str | None:
    if value is None:
        return None
    cleaned = str(value).strip()
    return cleaned or None


def _clean_short_str(value: Any, *, max_len: int = 120) -> str | None:
    if value is None or isinstance(value, (dict, list, tuple, set)):
        return None
    cleaned = " ".join(str(value).split()).strip()
    if not cleaned:
        return None
    return cleaned[:max_len]


def _is_sensitive_key(key: str) -> bool:
    normalized = key.strip().lower()
    if normalized in SENSITIVE_DIAGNOSTIC_KEYS:
        return True
    parts = [part for part in normalized.replace("-", "_").split("_") if part]
    return any(part in SENSITIVE_DIAGNOSTIC_KEYS for part in parts)


def _coerce_nonneg_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    return max(0, int(value))


def _coerce_nonneg_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(numeric) or numeric < 0.0:
        return None
    return round(numeric, 3)


def _compute_percentile(sorted_values: Sequence[float], percentile: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return round(sorted_values[0], 3)
    rank = (percentile / 100.0) * (len(sorted_values) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return round(sorted_values[lower], 3)
    weight = rank - lower
    interpolated = sorted_values[lower] * (1.0 - weight) + sorted_values[upper] * weight
    return round(interpolated, 3)


# ---------------------------------------------------------------------------
# P11.S2.T1: Multi-stage token usage breakdown
# ---------------------------------------------------------------------------


@dataclass
class _StageTokenAccumulator:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    provider_prompt_tokens: int = 0
    provider_completion_tokens: int = 0
    provider_total_tokens: int = 0
    estimated_prompt_tokens: int = 0
    estimated_completion_tokens: int = 0
    estimated_total_tokens: int = 0
    call_count: int = 0
    provider_call_count: int = 0
    estimated_call_count: int = 0
    retry_or_repair_count: int = 0
    models: list[str] = field(default_factory=list)

    @property
    def usage_source(self) -> UsageSource:
        if self.provider_call_count > 0 and self.estimated_call_count > 0:
            return "mixed"
        if self.provider_call_count > 0:
            return "provider"
        return "estimated"

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "provider_total_tokens": self.provider_total_tokens,
            "estimated_total_tokens": self.estimated_total_tokens,
            "usage_source": self.usage_source,
            "call_count": self.call_count,
            "request_count": self.call_count,
            "retry_or_repair_count": self.retry_or_repair_count,
            "models": list(self.models),
        }


class TokenUsageBreakdown:
    """Per-request, per-stage token accounting separating provider vs estimated counts."""

    def __init__(
        self,
        *,
        user_id: str | uuid.UUID | None = None,
        workspace_id: str | uuid.UUID | None = None,
    ) -> None:
        self._user_id = _normalize_id(user_id)
        self._workspace_id = _normalize_id(workspace_id)
        self._stages: dict[str, _StageTokenAccumulator] = {}
        self._attributions: list[dict[str, str | None]] = []
        if self._user_id is not None or self._workspace_id is not None:
            self._attributions.append(
                {"user_id": self._user_id, "workspace_id": self._workspace_id}
            )

        self._prompt_tokens = 0
        self._completion_tokens = 0
        self._total_tokens = 0
        self._provider_prompt_tokens = 0
        self._provider_completion_tokens = 0
        self._provider_total_tokens = 0
        self._estimated_prompt_tokens = 0
        self._estimated_completion_tokens = 0
        self._estimated_total_tokens = 0
        self._request_count = 0
        self._provider_call_count = 0
        self._estimated_call_count = 0
        self._retry_or_repair_count = 0

    def record_call(
        self,
        stage: TokenUsageStage,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int | None = None,
        usage_source: SingleCallUsageSource = "provider",
        is_retry_or_repair: bool = False,
        model: str | None = None,
        user_id: str | uuid.UUID | None = None,
        workspace_id: str | uuid.UUID | None = None,
    ) -> dict[str, Any]:
        """Record a single HTTP/model invocation (including retries/repairs) once."""
        normalized_stage = str(stage).strip().lower()
        if normalized_stage not in TOKEN_USAGE_STAGES:
            raise ValueError(
                f"Unknown token usage stage {stage!r}; expected one of {TOKEN_USAGE_STAGES}."
            )
        if usage_source not in ("provider", "estimated"):
            raise ValueError(
                f"Invalid usage_source {usage_source!r}; expected 'provider' or 'estimated'."
            )

        p_tok = _coerce_nonneg_int(prompt_tokens)
        c_tok = _coerce_nonneg_int(completion_tokens)
        if total_tokens is not None:
            t_tok = _coerce_nonneg_int(total_tokens)
            if t_tok == 0 and (p_tok + c_tok) > 0:
                t_tok = p_tok + c_tok
        else:
            t_tok = p_tok + c_tok

        eff_uid = _normalize_id(user_id)
        eff_wid = _normalize_id(workspace_id)
        if self._user_id is None and eff_uid is not None:
            self._user_id = eff_uid
        if self._workspace_id is None and eff_wid is not None:
            self._workspace_id = eff_wid
        if eff_uid is not None or eff_wid is not None:
            pair = {"user_id": eff_uid or self._user_id, "workspace_id": eff_wid or self._workspace_id}
            if pair not in self._attributions:
                self._attributions.append(pair)

        bucket = self._stages.get(normalized_stage)
        if bucket is None:
            bucket = _StageTokenAccumulator()
            self._stages[normalized_stage] = bucket

        self._prompt_tokens += p_tok
        self._completion_tokens += c_tok
        self._total_tokens += t_tok
        self._request_count += 1

        bucket.prompt_tokens += p_tok
        bucket.completion_tokens += c_tok
        bucket.total_tokens += t_tok
        bucket.call_count += 1

        if is_retry_or_repair:
            self._retry_or_repair_count += 1
            bucket.retry_or_repair_count += 1

        if usage_source == "provider":
            self._provider_prompt_tokens += p_tok
            self._provider_completion_tokens += c_tok
            self._provider_total_tokens += t_tok
            self._provider_call_count += 1
            bucket.provider_prompt_tokens += p_tok
            bucket.provider_completion_tokens += c_tok
            bucket.provider_total_tokens += t_tok
            bucket.provider_call_count += 1
        else:
            self._estimated_prompt_tokens += p_tok
            self._estimated_completion_tokens += c_tok
            self._estimated_total_tokens += t_tok
            self._estimated_call_count += 1
            bucket.estimated_prompt_tokens += p_tok
            bucket.estimated_completion_tokens += c_tok
            bucket.estimated_total_tokens += t_tok
            bucket.estimated_call_count += 1

        cleaned_model = _clean_short_str(model, max_len=160)
        if cleaned_model is not None and cleaned_model not in bucket.models:
            bucket.models.append(cleaned_model)

        return bucket.to_dict()

    @property
    def prompt_tokens(self) -> int:
        return self._prompt_tokens

    @property
    def completion_tokens(self) -> int:
        return self._completion_tokens

    @property
    def total_tokens(self) -> int:
        return self._total_tokens

    @property
    def provider_prompt_tokens(self) -> int:
        return self._provider_prompt_tokens

    @property
    def provider_completion_tokens(self) -> int:
        return self._provider_completion_tokens

    @property
    def provider_total_tokens(self) -> int:
        return self._provider_total_tokens

    @property
    def estimated_prompt_tokens(self) -> int:
        return self._estimated_prompt_tokens

    @property
    def estimated_completion_tokens(self) -> int:
        return self._estimated_completion_tokens

    @property
    def estimated_total_tokens(self) -> int:
        return self._estimated_total_tokens

    @property
    def request_count(self) -> int:
        return self._request_count

    @property
    def call_count(self) -> int:
        return self._request_count

    @property
    def retry_or_repair_count(self) -> int:
        return self._retry_or_repair_count

    @property
    def usage_source(self) -> UsageSource:
        if self._provider_call_count > 0 and self._estimated_call_count > 0:
            return "mixed"
        if self._provider_call_count > 0:
            return "provider"
        return "estimated"

    @property
    def by_stage(self) -> dict[str, dict[str, Any]]:
        return {stage: acc.to_dict() for stage, acc in self._stages.items()}

    @property
    def attribution(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "user_id": self._user_id,
            "workspace_id": self._workspace_id,
        }
        if len(self._attributions) > 1:
            payload["entries"] = [dict(entry) for entry in self._attributions]
        return payload

    def to_usage_dict(self) -> dict[str, Any]:
        """Return backend `_extract_usage_dict`-compatible usage summary with breakdown."""
        return {
            "prompt_tokens": self._prompt_tokens,
            "completion_tokens": self._completion_tokens,
            "total_tokens": self._total_tokens,
            "provider_prompt_tokens": self._provider_prompt_tokens,
            "provider_completion_tokens": self._provider_completion_tokens,
            "provider_total_tokens": self._provider_total_tokens,
            "estimated_prompt_tokens": self._estimated_prompt_tokens,
            "estimated_completion_tokens": self._estimated_completion_tokens,
            "estimated_total_tokens": self._estimated_total_tokens,
            "usage_source": self.usage_source,
            "request_count": self._request_count,
            "call_count": self._request_count,
            "retry_or_repair_count": self._retry_or_repair_count,
            "by_stage": self.by_stage,
            "attribution": self.attribution,
        }


# ---------------------------------------------------------------------------
# P11.S2.T2: Redacted structured diagnostics
# ---------------------------------------------------------------------------


def _sanitize_int_map(raw: Any) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        return {}
    cleaned: dict[str, int] = {}
    for k, v in raw.items():
        key = _clean_short_str(k, max_len=80)
        if not key or _is_sensitive_key(key) or isinstance(v, bool):
            continue
        try:
            cleaned[key] = max(0, int(v))
        except (TypeError, ValueError):
            continue
    return cleaned


def _sanitize_float_map(raw: Any) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        return {}
    cleaned: dict[str, float] = {}
    for k, v in raw.items():
        key = _clean_short_str(k, max_len=80)
        if not key or _is_sensitive_key(key):
            continue
        numeric = _coerce_nonneg_float(v)
        if numeric is not None:
            cleaned[key] = numeric
    return cleaned


def _sanitize_str_map(raw: Any) -> dict[str, str]:
    if not isinstance(raw, Mapping):
        return {}
    cleaned: dict[str, str] = {}
    for k, v in raw.items():
        key = _clean_short_str(k, max_len=80)
        if not key or _is_sensitive_key(key):
            continue
        val = _clean_short_str(v, max_len=160)
        if val is not None:
            cleaned[key] = val
    return cleaned


def _sanitize_coverage(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        return {}
    cleaned: dict[str, Any] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if key not in ALLOWED_COVERAGE_FIELDS or _is_sensitive_key(key):
            continue
        if key in ("covered_subquestions", "total_subquestions"):
            if not isinstance(v, bool):
                with contextlib.suppress(TypeError, ValueError):
                    cleaned[key] = max(0, int(v))
        elif key == "outcome":
            val = _clean_short_str(v, max_len=80)
            if val is not None:
                cleaned[key] = val
    return cleaned


def _sanitize_build_ids(raw: Any) -> list[str]:
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        return []
    cleaned: list[str] = []
    for item in raw:
        val = _clean_short_str(item, max_len=128)
        if val is not None and val not in cleaned:
            cleaned.append(val)
    return cleaned


def sanitize_diagnostic_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Enforce strict allowlist & strip all raw text/prompt/draft/reasoning keys."""
    if not isinstance(payload, Mapping):
        return {}

    sanitized: dict[str, Any] = {}
    for raw_key, raw_val in payload.items():
        key = str(raw_key).strip()
        if key not in ALLOWED_DIAGNOSTIC_FIELDS:
            continue

        if key == "stage_durations_ms":
            sanitized[key] = _sanitize_float_map(raw_val)
        elif key in ("model_versions", "prompt_versions"):
            sanitized[key] = _sanitize_str_map(raw_val)
        elif key in ("candidate_counts", "repair_counts"):
            sanitized[key] = _sanitize_int_map(raw_val)
        elif key == "coverage":
            sanitized[key] = _sanitize_coverage(raw_val)
        elif key == "build_ids":
            sanitized[key] = _sanitize_build_ids(raw_val)
        elif key in ("error_code", "request_id", "workspace_id", "user_id", "pipeline_version"):
            cleaned_scalar = _clean_short_str(raw_val, max_len=128)
            if cleaned_scalar is not None:
                sanitized[key] = cleaned_scalar
    return sanitized


class RedactedDiagnosticEvent(BaseModel):
    """Allowlisted, privacy-preserving operational diagnostic payload."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    request_id: str | None = None
    workspace_id: str | None = None
    user_id: str | None = None
    pipeline_version: str | None = None
    stage_durations_ms: dict[str, float] = Field(default_factory=dict)
    model_versions: dict[str, str] = Field(default_factory=dict)
    prompt_versions: dict[str, str] = Field(default_factory=dict)
    candidate_counts: dict[str, int] = Field(default_factory=dict)
    coverage: dict[str, Any] = Field(default_factory=dict)
    build_ids: list[str] = Field(default_factory=list)
    repair_counts: dict[str, int] = Field(default_factory=dict)
    error_code: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _sanitize_input(cls, data: Any) -> Any:
        if isinstance(data, Mapping):
            return sanitize_diagnostic_payload(data)
        return data

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> RedactedDiagnosticEvent:
        return cls.model_validate(sanitize_diagnostic_payload(payload))

    def to_dict(self) -> dict[str, Any]:
        return sanitize_diagnostic_payload(self.model_dump(exclude_none=True))

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    def emit_log(
        self,
        target_logger: logging.Logger | None = None,
        *,
        level: int = logging.INFO,
        message: str = "v2.diagnostic",
    ) -> dict[str, Any]:
        sanitized = self.to_dict()
        (target_logger or logger).log(
            level,
            "%s %s",
            message,
            json.dumps(sanitized, sort_keys=True, separators=(",", ":")),
        )
        return sanitized


def emit_redacted_diagnostic(
    payload: Mapping[str, Any] | RedactedDiagnosticEvent,
    *,
    target_logger: logging.Logger | None = None,
    level: int = logging.INFO,
    message: str = "v2.diagnostic",
) -> dict[str, Any]:
    """Sanitize and emit a diagnostic payload without exposing raw user/note text."""
    event = (
        payload
        if isinstance(payload, RedactedDiagnosticEvent)
        else RedactedDiagnosticEvent.from_payload(payload)
    )
    return event.emit_log(target_logger=target_logger, level=level, message=message)


# ---------------------------------------------------------------------------
# P11.S2.T3: Chat-vs-worker capacity isolation re-exported from app.nvidia.lanes
# (keeps `app.nvidia.client` free of `app.rag` circular imports).


# ---------------------------------------------------------------------------
# P11.S2.T4: Worker reliability metrics & baseline-derived alert definitions
# ---------------------------------------------------------------------------


DEFAULT_ALERT_THRESHOLDS: dict[str, dict[str, dict[str, Any]]] = {
    "quality": {
        "verifier_rejection_spike": {
            "category": "quality",
            "metric": "verifier_rejections_total",
            "threshold_rate": 0.15,
            "min_samples": 10,
            "window_seconds": 900,
            "severity": "warning",
            "description": "Verifier rejection rate exceeded baseline tolerance.",
        },
        "incomplete_extraction_spike": {
            "category": "quality",
            "metric": "build_failures_by_reason.EMPTY_CONTENT",
            "threshold_count": 5,
            "threshold_rate": 0.10,
            "window_seconds": 900,
            "severity": "warning",
            "description": "Incomplete extraction / empty content failures spiked.",
        },
        "groundedness_abstain_spike": {
            "category": "quality",
            "metric": "verifier_rejections_total",
            "threshold_rate": 0.25,
            "min_samples": 10,
            "window_seconds": 900,
            "severity": "critical",
            "description": "Sustained verifier/groundedness rejection spike.",
        },
    },
    "infrastructure": {
        "repeated_failed_builds": {
            "category": "infrastructure",
            "metric": "jobs_failed_total",
            "threshold_count": 5,
            "window_seconds": 300,
            "severity": "critical",
            "description": "Repeated background ingestion or build failures.",
        },
        "provider_error_rate_spike": {
            "category": "infrastructure",
            "metric": "provider_failures_total",
            "threshold_count": 5,
            "threshold_rate": 0.10,
            "window_seconds": 300,
            "severity": "critical",
            "description": "Elevated NVIDIA provider 429/5xx failure rate.",
        },
        "sustained_p95_latency_regression": {
            "category": "infrastructure",
            "metric": "stage_latency_ms.p95",
            "threshold_ms": 15_000.0,
            "min_samples": 10,
            "window_seconds": 600,
            "severity": "warning",
            "description": "Sustained P95 stage latency regression above baseline.",
        },
        "worker_lease_expiry_spike": {
            "category": "infrastructure",
            "metric": "leases_reaped_total",
            "threshold_count": 3,
            "window_seconds": 600,
            "severity": "critical",
            "description": "Worker lease expirations/reaps spiked indicating stalls or crashes.",
        },
        "worker_deadline_exceeded_spike": {
            "category": "infrastructure",
            "metric": "job_deadlines_exceeded_total",
            "threshold_count": 3,
            "window_seconds": 600,
            "severity": "critical",
            "description": "Worker job deadlines exceeded repeatedly.",
        },
    },
}

ALERT_THRESHOLDS = DEFAULT_ALERT_THRESHOLDS


class WorkerReliabilityMetrics:
    """Operational counters and bounded stage latency histograms for worker reliability."""

    def __init__(self, *, latency_window_size: int = _DEFAULT_STAGE_LATENCY_WINDOW) -> None:
        self._latency_window_size = max(10, int(latency_window_size))
        self.leases_reaped_total: int = 0
        self.jobs_completed_total: int = 0
        self.jobs_failed_total: int = 0
        self.jobs_cancelled_total: int = 0
        self.job_deadlines_exceeded_total: int = 0
        self.cleanup_runs_total: int = 0
        self.cleanup_items_removed_total: int = 0
        self.build_failures_by_reason: dict[str, int] = {}
        self.verifier_rejections_total: int = 0
        self.provider_failures_total: int = 0
        self._stage_latency_windows: dict[str, deque[float]] = {}

    @property
    def stage_latency_ms(self) -> dict[str, list[float]]:
        return {stage: list(samples) for stage, samples in self._stage_latency_windows.items()}

    def record_leases_reaped(self, count: int) -> None:
        self.leases_reaped_total += max(0, int(count))

    def record_job_completed(
        self,
        job_type: str | None = None,
        *,
        duration_ms: float | None = None,
    ) -> None:
        del job_type
        self.jobs_completed_total += 1
        if duration_ms is not None:
            self.observe_stage_latency("job_total", duration_ms)

    def record_job_failed(
        self,
        reason: str,
        *,
        job_type: str | None = None,
        is_provider_failure: bool = False,
        is_quality_rejection: bool = False,
    ) -> None:
        del job_type
        self.jobs_failed_total += 1
        clean_reason = _clean_short_str(reason, max_len=80) or "UNKNOWN_FAILURE"
        self.build_failures_by_reason[clean_reason] = (
            self.build_failures_by_reason.get(clean_reason, 0) + 1
        )
        if is_provider_failure:
            self.provider_failures_total += 1
        if is_quality_rejection:
            self.verifier_rejections_total += 1

    def record_job_cancelled(self, job_type: str | None = None) -> None:
        del job_type
        self.jobs_cancelled_total += 1

    def record_job_deadline_exceeded(self, job_type: str | None = None) -> None:
        del job_type
        self.job_deadlines_exceeded_total += 1

    def record_cleanup_run(self, *, items_removed: int = 0) -> None:
        self.cleanup_runs_total += 1
        self.cleanup_items_removed_total += max(0, int(items_removed))

    def record_verifier_rejection(self, count: int = 1) -> None:
        self.verifier_rejections_total += max(0, int(count))

    def record_provider_failure(self, count: int = 1) -> None:
        self.provider_failures_total += max(0, int(count))

    def observe_stage_latency(self, stage: str, duration_ms: float) -> None:
        clean_stage = _clean_short_str(stage, max_len=80)
        numeric = _coerce_nonneg_float(duration_ms)
        if not clean_stage or numeric is None:
            return
        window = self._stage_latency_windows.get(clean_stage)
        if window is None:
            window = deque(maxlen=self._latency_window_size)
            self._stage_latency_windows[clean_stage] = window
        window.append(numeric)

    def stage_latency_summary(self) -> dict[str, dict[str, float | int]]:
        summary: dict[str, dict[str, float | int]] = {}
        for stage, samples in self._stage_latency_windows.items():
            ordered = sorted(samples)
            if not ordered:
                continue
            summary[stage] = {
                "count": len(ordered),
                "min_ms": round(ordered[0], 3),
                "max_ms": round(ordered[-1], 3),
                "avg_ms": round(sum(ordered) / len(ordered), 3),
                "p50_ms": _compute_percentile(ordered, 50.0),
                "p95_ms": _compute_percentile(ordered, 95.0),
            }
        return summary

    def snapshot(self) -> dict[str, Any]:
        return {
            "leases_reaped_total": self.leases_reaped_total,
            "jobs_completed_total": self.jobs_completed_total,
            "jobs_failed_total": self.jobs_failed_total,
            "jobs_cancelled_total": self.jobs_cancelled_total,
            "job_deadlines_exceeded_total": self.job_deadlines_exceeded_total,
            "cleanup_runs_total": self.cleanup_runs_total,
            "cleanup_items_removed_total": self.cleanup_items_removed_total,
            "build_failures_by_reason": dict(self.build_failures_by_reason),
            "verifier_rejections_total": self.verifier_rejections_total,
            "provider_failures_total": self.provider_failures_total,
            "stage_latency_ms": self.stage_latency_summary(),
        }


def evaluate_worker_alerts(
    metrics: WorkerReliabilityMetrics,
    *,
    thresholds: Mapping[str, Mapping[str, Mapping[str, Any]]] = DEFAULT_ALERT_THRESHOLDS,
) -> list[dict[str, Any]]:
    """Evaluate current WorkerReliabilityMetrics against quality & infrastructure alert rules."""
    snap = metrics.snapshot()
    total_jobs = snap["jobs_completed_total"] + snap["jobs_failed_total"]
    triggered: list[dict[str, Any]] = []

    for category, rules in thresholds.items():
        for alert_name, rule in rules.items():
            metric_path = str(rule.get("metric") or "")
            if metric_path == "verifier_rejections_total":
                min_samples = int(rule.get("min_samples", 1))
                threshold_rate = float(rule.get("threshold_rate", 1.0))
                if total_jobs >= min_samples and total_jobs > 0:
                    rate = snap["verifier_rejections_total"] / total_jobs
                    if rate >= threshold_rate:
                        triggered.append(
                            {
                                "name": alert_name,
                                "category": category,
                                "severity": rule.get("severity", "warning"),
                                "value": round(rate, 4),
                            }
                        )
            elif metric_path == "stage_latency_ms.p95":
                min_samples = int(rule.get("min_samples", 1))
                threshold_ms = float(rule.get("threshold_ms", 0.0))
                for stage_name, stats in snap["stage_latency_ms"].items():
                    if int(stats["count"]) >= min_samples and float(stats["p95_ms"]) >= threshold_ms:
                        triggered.append(
                            {
                                "name": alert_name,
                                "category": category,
                                "severity": rule.get("severity", "warning"),
                                "stage": stage_name,
                                "value": float(stats["p95_ms"]),
                            }
                        )
            elif metric_path.startswith("build_failures_by_reason."):
                reason = metric_path.split(".", 1)[1]
                count = int(snap["build_failures_by_reason"].get(reason, 0))
                threshold_count = int(rule.get("threshold_count", 1))
                if count >= threshold_count:
                    triggered.append(
                        {
                            "name": alert_name,
                            "category": category,
                            "severity": rule.get("severity", "warning"),
                            "value": count,
                        }
                    )
            elif metric_path in snap and isinstance(snap[metric_path], int):
                threshold_count = int(rule.get("threshold_count", 1))
                if snap[metric_path] >= threshold_count:
                    triggered.append(
                        {
                            "name": alert_name,
                            "category": category,
                            "severity": rule.get("severity", "warning"),
                            "value": snap[metric_path],
                        }
                    )
    return triggered


__all__ = [
    "ALERT_THRESHOLDS",
    "ALLOWED_COVERAGE_FIELDS",
    "ALLOWED_DIAGNOSTIC_FIELDS",
    "DEFAULT_ALERT_THRESHOLDS",
    "SENSITIVE_DIAGNOSTIC_KEYS",
    "TOKEN_USAGE_STAGES",
    "ProviderLane",
    "ProviderLaneLimiter",
    "RedactedDiagnosticEvent",
    "TokenUsageBreakdown",
    "TokenUsageStage",
    "UsageSource",
    "WorkerReliabilityMetrics",
    "emit_redacted_diagnostic",
    "evaluate_worker_alerts",
    "get_active_provider_lane",
    "sanitize_diagnostic_payload",
    "use_provider_lane",
]
