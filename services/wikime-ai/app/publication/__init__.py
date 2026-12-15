"""Publication and derived index build orchestration for WikiMe v2 knowledge pipelines."""

from __future__ import annotations

from app.publication.legacy_backfill import (
    LegacyBackfillItemResult,
    LegacyBackfillReport,
    LegacyBackfillRunner,
    LegacyBackfillStore,
    LegacyInventoryEntry,
    LegacyProvenanceQuality,
    UnsafeBuildRollbackError,
    classify_legacy_memory,
    make_backfill_source_revision_id,
)
from app.publication.reembed import (
    ReembedError,
    ReembedGenerationRunner,
    ReembedResult,
)
from app.publication.tag_sync import TagSyncOutcome, TagVectorSyncWorker
from app.publication.v2_builder import (
    BuildValidationError,
    ChunkIdentifierInput,
    EmbeddedBuildVectors,
    V2BuildArtifactBuilder,
    V2BuildStageResult,
    embedding_fingerprint_from_settings,
    extract_chunk_identifiers,
    make_v2_point_id,
)
from app.publication.v2_publisher import (
    V2PublicationCoordinator,
    V2PublicationRequest,
    V2PublicationResult,
    V2ReconciliationReport,
)

__all__ = [
    "BuildValidationError",
    "ChunkIdentifierInput",
    "EmbeddedBuildVectors",
    "LegacyBackfillItemResult",
    "LegacyBackfillReport",
    "LegacyBackfillRunner",
    "LegacyBackfillStore",
    "LegacyInventoryEntry",
    "LegacyProvenanceQuality",
    "ReembedError",
    "ReembedGenerationRunner",
    "ReembedResult",
    "TagSyncOutcome",
    "TagVectorSyncWorker",
    "UnsafeBuildRollbackError",
    "V2BuildArtifactBuilder",
    "V2BuildStageResult",
    "V2PublicationCoordinator",
    "V2PublicationRequest",
    "V2PublicationResult",
    "V2ReconciliationReport",
    "classify_legacy_memory",
    "embedding_fingerprint_from_settings",
    "extract_chunk_identifiers",
    "make_backfill_source_revision_id",
    "make_v2_point_id",
]
