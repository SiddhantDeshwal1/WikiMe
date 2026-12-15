"""Embedding configuration fingerprint shared by the DB and AI services (V1_044 A2).

An index generation is only queryable when the query-time embedding configuration
equals the configuration that produced its vectors. ``EmbeddingFingerprint`` is the
canonical description of that configuration and ``generation_fingerprint`` its
deterministic SHA-256 identity.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class EmbeddingFingerprint(BaseModel):
    """Immutable description of the embedding configuration behind an index build."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    model_version: str = Field(min_length=1)
    dimension: int = Field(gt=0)
    passage_input_type: str = Field(min_length=1)
    query_input_type: str = Field(min_length=1)
    normalization: str = Field(min_length=1)

    def canonical_json(self) -> str:
        return json.dumps(
            self.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )

    @property
    def generation_fingerprint(self) -> str:
        """SHA-256 hex digest of the canonical JSON representation."""
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    @property
    def generation_label(self) -> str:
        """Short human-readable label for operators (not an identity)."""
        return f"{self.model}@{self.dimension}:{self.generation_fingerprint[:12]}"

    def differences(self, other: EmbeddingFingerprint) -> list[str]:
        """Names of fields that differ between two fingerprints (empty when equal)."""
        return [
            name
            for name in type(self).model_fields
            if getattr(self, name) != getattr(other, name)
        ]

    def to_manifest_dict(self) -> dict[str, Any]:
        """Dictionary stored at ``manifest_json["embedding"]``."""
        data = self.model_dump(mode="json")
        data["generation_fingerprint"] = self.generation_fingerprint
        return data

    @classmethod
    def from_manifest_dict(cls, data: Mapping[str, Any]) -> EmbeddingFingerprint:
        payload = {k: v for k, v in dict(data).items() if k != "generation_fingerprint"}
        return cls.model_validate(payload)


__all__ = ["EmbeddingFingerprint"]
