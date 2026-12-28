"""Build state transition table and evidence repository exceptions."""

from __future__ import annotations

from typing import Any

BUILD_STATE_TRANSITIONS: dict[str, frozenset[str]] = {
    "PENDING": frozenset({"BUILDING", "FAILED"}),
    "BUILDING": frozenset({"VALIDATED", "FAILED"}),
    "VALIDATED": frozenset({"ACTIVE", "FAILED"}),
    "ACTIVE": frozenset({"VALIDATED", "FAILED"}),
    "FAILED": frozenset(),
}


class ImmutableSourceRevisionError(RuntimeError):
    """Raised when attempting to mutate an immutable knowledge_source_revisions payload."""


class InvalidBuildTransitionError(ValueError):
    """Raised when a knowledge_index_builds state transition violates the build lifecycle."""


class UnsafeBuildRollbackError(RuntimeError):
    """Raised when rolling back to a build would resurrect deleted or superseded state."""


class KnowledgeRevisionConflictError(RuntimeError):
    """Raised when optimistic concurrency or precondition checks fail during atomic activation."""

    def __init__(
        self,
        message: str,
        field_name: str,
        expected: Any = None,
        actual: Any = None,
        latest_state: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.field_name = field_name
        self.expected = expected
        self.actual = actual
        self.latest_state = latest_state
