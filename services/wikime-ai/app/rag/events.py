"""Canonical SSE event envelope shared across WikiMe AI chat orchestration."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class RagEvent:
    """Typed SSE event emitted by ``POST /internal/v1/rag/stream``."""

    event: str
    data: dict[str, Any] = field(default_factory=dict)

    def to_sse_frame(self) -> str:
        """Serialize to standard RFC/WHATWG Server-Sent Event frame."""
        payload = json.dumps(self.data, ensure_ascii=False, separators=(",", ":"))
        return f"event: {self.event}\ndata: {payload}\n\n"

    def to_sse(self) -> str:
        """Compatibility alias for :meth:`to_sse_frame`."""
        return self.to_sse_frame()
