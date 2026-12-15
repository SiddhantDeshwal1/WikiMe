"""Phase 12 Stage 12.1 (`P12.S1.T1`–`T2`, `T4`) legacy backfill inventory, resumable builder & rollback safety.

Implements:
- `LegacyProvenanceQuality` & `classify_legacy_memory`: deterministic classification
  of legacy v1 memories into:
  - `AUTHORITATIVE_PASTED_TEXT` (`ingest_drafts.raw_text_input` pasted text)
  - `RECONSTRUCTED_EXTRACTED_TEXT` (`item_versions.extracted_text` without raw paste)
  - `FILE_BASELINE_ADAPTER` (`.pdf`/`.docx`/file uploads kept on verified baseline adapter)
  - `SUMMARY_ONLY_UNRECOVERABLE` (title/summary only — never treated as source text)
  while strictly preserving approved `item.title` and `item_version.summary`.
- `LegacyBackfillStore` Protocol: narrow database abstraction for inventory, immutable
  source revision creation, `(item_version_id, manifest_fingerprint)` checkpoints, and
  safe build rollback.
- `LegacyBackfillRunner`: resumable side-by-side v2 generation builder that stages
  v2 source revisions, lossless chunks, and `VALIDATED` builds beside v1 without
  overwriting v1 state or approved titles/summaries, and enforces safe rollback guards
  (`UnsafeBuildRollbackError`) against deletion tombstones, pre-correction superseded
  revisions, and mismatched `manifest_fingerprint`.
"""

from __future__ import annotations

import inspect
import uuid
from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import ConfigDict, Field
from wikime_db.contracts import (
    CONTRACT_SCHEMA_VERSION,
    ProcessingManifest,
    StrictContractModel,
    compute_config_checksum,
)
from wikime_db.embedding_fingerprint import EmbeddingFingerprint
from wikime_db.hashing import compute_approx_fingerprint, compute_exact_source_sha256
from wikime_db.repositories._base import as_uuid
from wikime_db.repositories.evidence import UnsafeBuildRollbackError
from wikime_db.vector_store import EMBEDDING_DIMENSION

from app.chunking.contextualizer import ChunkContextualizer, ManifestChunkArtifact
from app.chunking.tokenizer import PinnedLosslessTokenizer
from app.chunking.v2_chunker import V2BoundedChunker
from app.extraction.lossless_parser import parse_lossless_blocks
from app.publication.v2_builder import (
    V2BuildArtifactBuilder,
    V2BuildStageResult,
    embedding_fingerprint_from_settings,
)

WIKIME_LEGACY_BACKFILL_NAMESPACE = uuid.UUID("8f5c7e92-31b4-4d6e-9a21-6c8b0e4f7219")

_PASTED_SOURCE_KINDS: frozenset[str] = frozenset({"pasted_text", "paste", "text"})
_DELETED_STATUSES: frozenset[str] = frozenset({"DELETED", "SUPERSEDED"})
_COMPLETED_CHECKPOINT_STATUSES: frozenset[str] = frozenset(
    {"completed", "staged", "validated"}
)
_FILE_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pdf",
        ".docx",
        ".doc",
        ".pptx",
        ".ppt",
        ".xlsx",
        ".xls",
        ".csv",
        ".rtf",
        ".odt",
        ".epub",
        ".txt",
        ".md",
        ".markdown",
    }
)


class LegacyProvenanceQuality(StrEnum):
    """Classification of legacy v1 memory provenance recoverability."""

    AUTHORITATIVE_PASTED_TEXT = "authoritative_pasted_text"
    RECONSTRUCTED_EXTRACTED_TEXT = "reconstructed_extracted_text"
    FILE_BASELINE_ADAPTER = "file_baseline_adapter"
    SUMMARY_ONLY_UNRECOVERABLE = "summary_only_unrecoverable"


class LegacyInventoryEntry(StrictContractModel):
    """Deterministic inventory classification preserving approved title/summary untouched."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    item_id: str
    item_version_id: str
    workspace_id: str
    user_id: str
    classification: LegacyProvenanceQuality
    provenance_quality: Literal[
        "exact_original",
        "reconstructed",
        "file_baseline",
        "unavailable",
    ]
    is_reconstructed: bool
    ksr_provenance_quality: Literal["exact_original", "reconstructed"] | None = None
    ksr_source_kind: Literal["pasted_text", "file", "correction"] | None = None
    recoverable_source_text: str | None = None
    source_sha256: str | None = None
    approx_fingerprint: str | None = None
    source_kind: str | None = None
    filename: str | None = None
    preserved_title: str = ""
    preserved_summary: str = ""
    ingest_id: str | None = None
    upload_source_id: str | None = None
    version_number: int = 1
    current_correction_revision: int = 0
    is_deleted: bool = False
    lifecycle_status: str | None = None
    version_status: str | None = None
    active_knowledge_build_id: str | None = None
    existing_source_revision_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class LegacyBackfillItemResult(StrictContractModel):
    """Structured per-item outcome of side-by-side legacy backfill execution."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    item_id: str
    item_version_id: str
    classification: LegacyProvenanceQuality
    provenance_quality: str
    is_reconstructed: bool
    action: Literal[
        "staged_v2_beside_v1",
        "resumed_from_checkpoint",
        "kept_on_verified_baseline_adapter",
        "skipped_summary_not_source",
        "skipped_deleted_or_superseded",
        "dry_run_ready",
    ]
    resumed_from_checkpoint: bool = False
    source_revision_id: str | None = None
    build_id: str | None = None
    build_state: str | None = None
    manifest_fingerprint: str | None = None
    preserved_title: str = ""
    preserved_summary: str = ""
    title_overwritten: Literal[False] = False
    summary_overwritten: Literal[False] = False


class LegacyBackfillReport(StrictContractModel):
    """Aggregate report across a workspace legacy backfill run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    workspace_id: str
    user_id: str
    total_scanned: int = Field(ge=0)
    staged_count: int = Field(ge=0)
    resumed_count: int = Field(ge=0)
    file_adapter_kept_count: int = Field(ge=0)
    summary_skipped_count: int = Field(ge=0)
    deleted_skipped_count: int = Field(ge=0)
    dry_run_ready_count: int = Field(ge=0)
    results: list[LegacyBackfillItemResult] = Field(default_factory=list)


@runtime_checkable
class LegacyBackfillStore(Protocol):
    """Narrow storage protocol for legacy inventory, checkpoints, and safe rollback."""

    async def list_legacy_items_for_backfill(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 500,
        after_item_id: uuid.UUID | str | None = None,
    ) -> list[dict[str, Any]]:
        ...

    async def create_backfill_source_revision(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        ingest_id: uuid.UUID | str | None,
        source_kind: str,
        exact_text: str,
        exact_sha256: str,
        approx_fingerprint: str | None,
        provenance_quality: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        ...

    async def get_backfill_checkpoint(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        manifest_fingerprint: str,
    ) -> dict[str, Any] | None:
        ...

    async def save_backfill_checkpoint(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        item_id: uuid.UUID | str,
        item_version_id: uuid.UUID | str,
        manifest_fingerprint: str,
        source_revision_id: uuid.UUID | str | None,
        build_id: uuid.UUID | str | None,
        status: str,
        provenance_quality: str,
        action: str,
        details: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        ...

    async def rollback_build_safely(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        target_build_id: uuid.UUID | str,
        expected_manifest_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        ...


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _filter_supported_kwargs(
    fn: Any,
    candidate_kwargs: Mapping[str, Any],
) -> dict[str, Any]:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return dict(candidate_kwargs)
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(candidate_kwargs)
    return {k: v for k, v in candidate_kwargs.items() if k in params}


def _clean_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _looks_like_file_upload(
    *,
    source_kind: str | None,
    filename: str | None,
    storage_key: str | None,
    declared_mime: str | None,
    detected_mime: str | None,
) -> bool:
    if source_kind == "file":
        return True
    if source_kind in _PASTED_SOURCE_KINDS:
        return False
    if storage_key:
        return True
    if filename:
        ext = Path(filename).suffix.lower()
        if ext in _FILE_EXTENSIONS:
            return True
    for mime in (declared_mime, detected_mime):
        if mime and mime.lower() in {
            "application/pdf",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/msword",
        }:
            return True
    return False


def make_backfill_source_revision_id(
    item_version_id: uuid.UUID | str,
    source_sha256: str,
) -> uuid.UUID:
    """Return a deterministic UUIDv5 source revision ID for idempotent backfill restarts."""
    ver_id = str(item_version_id).strip()
    if not ver_id:
        raise ValueError("item_version_id must be non-empty.")
    if not source_sha256 or not source_sha256.strip():
        raise ValueError("source_sha256 must be non-empty.")
    key = f"legacy-backfill-rev:{ver_id}:{source_sha256.strip()}"
    return uuid.uuid5(WIKIME_LEGACY_BACKFILL_NAMESPACE, key)


def classify_legacy_memory(record: Mapping[str, Any]) -> LegacyInventoryEntry:
    """Deterministically classify a legacy memory while leaving approved title/summary untouched."""
    item_id = _clean_optional_str(record.get("item_id") or record.get("id"))
    if not item_id:
        raise ValueError("Legacy memory record must include item_id or id.")

    item_version_id = _clean_optional_str(
        record.get("item_version_id")
        or record.get("current_version_id")
        or record.get("version_id")
    )
    if not item_version_id:
        raise ValueError(
            f"Legacy memory {item_id} must include item_version_id or current_version_id."
        )

    workspace_id = _clean_optional_str(record.get("workspace_id"))
    user_id = _clean_optional_str(record.get("user_id"))
    if not workspace_id or not user_id:
        raise ValueError(
            f"Legacy memory {item_id} must include workspace_id and user_id."
        )

    # Preserve existing approved title & summary verbatim without rewriting.
    raw_title = record.get("title")
    if raw_title is None:
        raw_title = record.get("item_title")
    preserved_title = raw_title if isinstance(raw_title, str) else str(raw_title or "")

    raw_summary = record.get("summary")
    if raw_summary is None:
        raw_summary = record.get("version_summary")
    if raw_summary is None:
        raw_summary = record.get("item_summary")
    preserved_summary = (
        raw_summary if isinstance(raw_summary, str) else str(raw_summary or "")
    )

    upload_source_kind = _clean_optional_str(record.get("upload_source_kind"))
    item_source_kind = _clean_optional_str(record.get("source_kind"))
    resolved_source_kind = (
        (upload_source_kind or item_source_kind or "").strip().lower() or None
    )

    filename = _clean_optional_str(
        record.get("original_filename")
        or record.get("filename")
        or record.get("source_filename")
    )
    storage_key = _clean_optional_str(record.get("storage_key"))
    declared_mime = _clean_optional_str(record.get("declared_mime"))
    detected_mime = _clean_optional_str(record.get("detected_mime"))

    raw_text_input = record.get("raw_text_input")
    has_raw_text = isinstance(raw_text_input, str) and bool(raw_text_input.strip())

    extracted_text = record.get("extracted_text")
    has_extracted_text = isinstance(extracted_text, str) and bool(
        extracted_text.strip()
    )

    is_file_source = _looks_like_file_upload(
        source_kind=resolved_source_kind,
        filename=filename,
        storage_key=storage_key,
        declared_mime=declared_mime,
        detected_mime=detected_mime,
    )

    lifecycle_status = _clean_optional_str(record.get("lifecycle_status"))
    version_status = _clean_optional_str(record.get("version_status"))
    is_deleted = (
        record.get("deleted_at") is not None
        or (lifecycle_status is not None and lifecycle_status.upper() in _DELETED_STATUSES)
        or (version_status is not None and version_status.upper() in _DELETED_STATUSES)
    )

    raw_version_number = record.get("version_number")
    version_number = (
        int(raw_version_number)
        if raw_version_number is not None and not isinstance(raw_version_number, bool)
        else 1
    )
    raw_corr_rev = record.get("current_correction_revision")
    current_correction_revision = (
        int(raw_corr_rev)
        if raw_corr_rev is not None and not isinstance(raw_corr_rev, bool)
        else 0
    )

    base_kwargs: dict[str, Any] = {
        "item_id": item_id,
        "item_version_id": item_version_id,
        "workspace_id": workspace_id,
        "user_id": user_id,
        "source_kind": resolved_source_kind,
        "filename": filename,
        "preserved_title": preserved_title,
        "preserved_summary": preserved_summary,
        "ingest_id": _clean_optional_str(
            record.get("ingest_id") or record.get("ingest_draft_id")
        ),
        "upload_source_id": _clean_optional_str(record.get("upload_source_id")),
        "version_number": version_number,
        "current_correction_revision": current_correction_revision,
        "is_deleted": is_deleted,
        "lifecycle_status": lifecycle_status,
        "version_status": version_status,
        "active_knowledge_build_id": _clean_optional_str(
            record.get("active_knowledge_build_id")
        ),
        "existing_source_revision_id": _clean_optional_str(
            record.get("source_revision_id")
        ),
    }

    if has_raw_text and not is_file_source:
        assert isinstance(raw_text_input, str)
        return LegacyInventoryEntry(
            **base_kwargs,
            classification=LegacyProvenanceQuality.AUTHORITATIVE_PASTED_TEXT,
            provenance_quality="exact_original",
            is_reconstructed=False,
            ksr_provenance_quality="exact_original",
            ksr_source_kind="pasted_text",
            recoverable_source_text=raw_text_input,
            source_sha256=compute_exact_source_sha256(raw_text_input),
            approx_fingerprint=compute_approx_fingerprint(raw_text_input),
            metadata={"recovery_path": "ingest_drafts.raw_text_input"},
        )

    if is_file_source:
        return LegacyInventoryEntry(
            **base_kwargs,
            classification=LegacyProvenanceQuality.FILE_BASELINE_ADAPTER,
            provenance_quality="file_baseline",
            is_reconstructed=False,
            ksr_provenance_quality=None,
            ksr_source_kind=None,
            recoverable_source_text=None,
            source_sha256=None,
            approx_fingerprint=None,
            metadata={
                "recovery_path": "verified_baseline_adapter",
                "file_migration_deferred": True,
            },
        )

    if has_extracted_text:
        assert isinstance(extracted_text, str)
        return LegacyInventoryEntry(
            **base_kwargs,
            classification=LegacyProvenanceQuality.RECONSTRUCTED_EXTRACTED_TEXT,
            provenance_quality="reconstructed",
            is_reconstructed=True,
            ksr_provenance_quality="reconstructed",
            ksr_source_kind="pasted_text",
            recoverable_source_text=extracted_text,
            source_sha256=compute_exact_source_sha256(extracted_text),
            approx_fingerprint=compute_approx_fingerprint(extracted_text),
            metadata={"recovery_path": "item_versions.extracted_text"},
        )

    return LegacyInventoryEntry(
        **base_kwargs,
        classification=LegacyProvenanceQuality.SUMMARY_ONLY_UNRECOVERABLE,
        provenance_quality="unavailable",
        is_reconstructed=False,
        ksr_provenance_quality=None,
        ksr_source_kind=None,
        recoverable_source_text=None,
        source_sha256=None,
        approx_fingerprint=None,
        metadata={"recovery_path": "unrecoverable_summary_only"},
    )


class LegacyBackfillRunner:
    """Resumable side-by-side v2 backfill builder and safe rollback guard."""

    def __init__(
        self,
        *,
        store: LegacyBackfillStore,
        builder: V2BuildArtifactBuilder | Any | None = None,
        embedding_dimension: int = EMBEDDING_DIMENSION,
        schema_version: str = CONTRACT_SCHEMA_VERSION,
        parser_version: str = "lossless_v1",
        tokenizer_version: str = "tiktoken-0.14.0:cl100k_base",
        chunker_version: str = "v2_chunker_400_600_50",
        embedding_model_version: str = "nvidia/nemotron-3.5-embed-1b",
        target_tokens: int = 400,
        hard_max_tokens: int = 600,
        overlap_tokens: int = 50,
        config_checksum: str | None = None,
        tokenizer: PinnedLosslessTokenizer | None = None,
        embedding_fingerprint: EmbeddingFingerprint | None = None,
    ) -> None:
        if store is None:
            raise ValueError("store must not be None.")
        if isinstance(embedding_dimension, bool) or int(embedding_dimension) < 1:
            raise ValueError("embedding_dimension must be a positive integer.")

        resolved_dim = int(embedding_dimension)
        if embedding_fingerprint is not None:
            if embedding_fingerprint.dimension != resolved_dim:
                raise ValueError(
                    f"embedding_fingerprint.dimension ({embedding_fingerprint.dimension}) "
                    f"must match embedding_dimension ({resolved_dim})."
                )
            resolved_fp = embedding_fingerprint
        else:
            builder_fp = (
                getattr(builder, "embedding_fingerprint", None)
                if builder is not None
                else None
            )
            if (
                isinstance(builder_fp, EmbeddingFingerprint)
                and builder_fp.dimension == resolved_dim
                and embedding_model_version == "nvidia/nemotron-3.5-embed-1b"
            ):
                resolved_fp = builder_fp
            else:
                resolved_fp = embedding_fingerprint_from_settings(
                    model=embedding_model_version,
                    model_version=embedding_model_version,
                    dimension=resolved_dim,
                )

        self._store = store
        self._builder = builder
        self._embedding_dimension = resolved_dim
        self._schema_version = schema_version
        self._parser_version = parser_version
        self._tokenizer_version = tokenizer_version
        self._chunker_version = chunker_version
        self._embedding_fingerprint = resolved_fp
        self._embedding_model_version = resolved_fp.model_version
        self._tokenizer = tokenizer or PinnedLosslessTokenizer()
        self._chunker = V2BoundedChunker(
            target_tokens=target_tokens,
            hard_max_tokens=hard_max_tokens,
            overlap_tokens=overlap_tokens,
            tokenizer=self._tokenizer,
        )
        self._contextualizer = ChunkContextualizer(tokenizer=self._tokenizer)
        self._config_checksum = config_checksum or compute_config_checksum(
            {
                "mode": "legacy_backfill_side_by_side",
                "target_tokens": target_tokens,
                "hard_max_tokens": hard_max_tokens,
                "overlap_tokens": overlap_tokens,
                "parser_version": parser_version,
                "tokenizer_version": tokenizer_version,
                "chunker_version": chunker_version,
                "embedding_dimension": self._embedding_dimension,
            }
        )

    @property
    def embedding_fingerprint(self) -> EmbeddingFingerprint:
        return self._embedding_fingerprint

    def build_manifest(
        self,
        *,
        source_revision_id: uuid.UUID | str,
        source_sha256: str,
    ) -> ProcessingManifest:
        """Build an immutable ProcessingManifest bound to a source revision & hash."""
        return ProcessingManifest(
            schema_version=self._schema_version,
            parser_version=self._parser_version,
            tokenizer_version=self._tokenizer_version,
            chunker_version=self._chunker_version,
            prompt_versions={"contextualizer": "deterministic_only"},
            model_versions={"embedding": self._embedding_model_version},
            embedding_dimension=self._embedding_dimension,
            source_revision_id=str(source_revision_id),
            source_sha256=source_sha256,
            config_checksum=self._config_checksum,
            embedding_generation=self._embedding_fingerprint.generation_fingerprint,
        )

    async def _build_chunks_for_entry(
        self,
        *,
        entry: LegacyInventoryEntry,
        exact_text: str,
        manifest: ProcessingManifest,
    ) -> list[ManifestChunkArtifact]:
        parsed = parse_lossless_blocks(
            exact_text,
            document_title=entry.preserved_title or None,
        )
        chunking_result = self._chunker.chunk_document(parsed)
        return await self._contextualizer.contextualize_chunks(
            parsed,
            chunking_result.chunks,
            manifest=manifest,
            document_title=entry.preserved_title or None,
            enable_llm_contextualization=False,
        )

    async def process_record(
        self,
        record: Mapping[str, Any],
        *,
        dry_run: bool = False,
    ) -> LegacyBackfillItemResult:
        """Classify and backfill a single legacy memory without overwriting v1 state."""
        entry = classify_legacy_memory(record)

        if entry.is_deleted:
            return LegacyBackfillItemResult(
                item_id=entry.item_id,
                item_version_id=entry.item_version_id,
                classification=entry.classification,
                provenance_quality=entry.provenance_quality,
                is_reconstructed=entry.is_reconstructed,
                action="skipped_deleted_or_superseded",
                preserved_title=entry.preserved_title,
                preserved_summary=entry.preserved_summary,
            )

        if entry.classification == LegacyProvenanceQuality.SUMMARY_ONLY_UNRECOVERABLE:
            return LegacyBackfillItemResult(
                item_id=entry.item_id,
                item_version_id=entry.item_version_id,
                classification=entry.classification,
                provenance_quality=entry.provenance_quality,
                is_reconstructed=False,
                action="skipped_summary_not_source",
                preserved_title=entry.preserved_title,
                preserved_summary=entry.preserved_summary,
            )

        if entry.classification == LegacyProvenanceQuality.FILE_BASELINE_ADAPTER:
            return LegacyBackfillItemResult(
                item_id=entry.item_id,
                item_version_id=entry.item_version_id,
                classification=entry.classification,
                provenance_quality=entry.provenance_quality,
                is_reconstructed=False,
                action="kept_on_verified_baseline_adapter",
                preserved_title=entry.preserved_title,
                preserved_summary=entry.preserved_summary,
            )

        assert entry.recoverable_source_text is not None
        assert entry.source_sha256 is not None
        assert entry.ksr_provenance_quality is not None
        assert entry.ksr_source_kind is not None

        deterministic_rev_id = (
            as_uuid(entry.existing_source_revision_id)
            if entry.existing_source_revision_id is not None
            else make_backfill_source_revision_id(
                entry.item_version_id, entry.source_sha256
            )
        )
        checkpoint_manifest = self.build_manifest(
            source_revision_id=deterministic_rev_id,
            source_sha256=entry.source_sha256,
        )
        checkpoint_key_fp = checkpoint_manifest.manifest_fingerprint

        existing_cp = await _maybe_await(
            self._store.get_backfill_checkpoint(
                workspace_id=entry.workspace_id,
                user_id=entry.user_id,
                item_version_id=entry.item_version_id,
                manifest_fingerprint=checkpoint_key_fp,
            )
        )

        if (
            existing_cp is not None
            and str(existing_cp.get("item_version_id")) == entry.item_version_id
            and existing_cp.get("manifest_fingerprint") == checkpoint_key_fp
            and str(existing_cp.get("status") or "").lower()
            in _COMPLETED_CHECKPOINT_STATUSES
        ):
            details = existing_cp.get("details") or {}
            return LegacyBackfillItemResult(
                item_id=entry.item_id,
                item_version_id=entry.item_version_id,
                classification=entry.classification,
                provenance_quality=entry.provenance_quality,
                is_reconstructed=entry.is_reconstructed,
                action="resumed_from_checkpoint",
                resumed_from_checkpoint=True,
                source_revision_id=_clean_optional_str(
                    existing_cp.get("source_revision_id")
                ),
                build_id=_clean_optional_str(existing_cp.get("build_id")),
                build_state=_clean_optional_str(
                    details.get("build_state") or existing_cp.get("build_state")
                ),
                manifest_fingerprint=checkpoint_key_fp,
                preserved_title=entry.preserved_title,
                preserved_summary=entry.preserved_summary,
            )

        if dry_run:
            return LegacyBackfillItemResult(
                item_id=entry.item_id,
                item_version_id=entry.item_version_id,
                classification=entry.classification,
                provenance_quality=entry.provenance_quality,
                is_reconstructed=entry.is_reconstructed,
                action="dry_run_ready",
                manifest_fingerprint=checkpoint_key_fp,
                preserved_title=entry.preserved_title,
                preserved_summary=entry.preserved_summary,
            )

        if self._builder is None:
            raise ValueError(
                "V2BuildArtifactBuilder must be configured when dry_run=False."
            )

        resumed_rev_id = (
            _clean_optional_str(existing_cp.get("source_revision_id"))
            if existing_cp is not None
            and str(existing_cp.get("item_version_id")) == entry.item_version_id
            and existing_cp.get("manifest_fingerprint") == checkpoint_key_fp
            else None
        )

        if resumed_rev_id is not None:
            rev_id = resumed_rev_id
        else:
            rev_meta = {
                "legacy_backfill": True,
                "classification": entry.classification.value,
                "is_reconstructed": entry.is_reconstructed,
                "item_id": entry.item_id,
                "item_version_id": entry.item_version_id,
                "preserved_title": entry.preserved_title,
            }
            create_kwargs = _filter_supported_kwargs(
                self._store.create_backfill_source_revision,
                {
                    "source_revision_id": deterministic_rev_id,
                    "workspace_id": entry.workspace_id,
                    "user_id": entry.user_id,
                    "item_id": entry.item_id,
                    "item_version_id": entry.item_version_id,
                    "ingest_id": entry.ingest_id,
                    "source_kind": entry.ksr_source_kind,
                    "exact_text": entry.recoverable_source_text,
                    "exact_sha256": entry.source_sha256,
                    "approx_fingerprint": entry.approx_fingerprint,
                    "provenance_quality": entry.ksr_provenance_quality,
                    "metadata": rev_meta,
                },
            )
            created_rev = await _maybe_await(
                self._store.create_backfill_source_revision(**create_kwargs)
            )
            rev_id = str(created_rev["id"])

            await _maybe_await(
                self._store.save_backfill_checkpoint(
                    workspace_id=entry.workspace_id,
                    user_id=entry.user_id,
                    item_id=entry.item_id,
                    item_version_id=entry.item_version_id,
                    manifest_fingerprint=checkpoint_key_fp,
                    source_revision_id=rev_id,
                    build_id=None,
                    status="in_progress",
                    provenance_quality=entry.provenance_quality,
                    action="source_revision_created",
                    details={"is_reconstructed": entry.is_reconstructed},
                )
            )

        build_manifest = (
            checkpoint_manifest
            if str(rev_id) == str(deterministic_rev_id)
            else self.build_manifest(
                source_revision_id=rev_id,
                source_sha256=entry.source_sha256,
            )
        )
        artifacts = await self._build_chunks_for_entry(
            entry=entry,
            exact_text=entry.recoverable_source_text,
            manifest=build_manifest,
        )
        summary_for_routing = (
            entry.preserved_summary if entry.preserved_summary.strip() else None
        )
        build_result: V2BuildStageResult = await _maybe_await(
            self._builder.run_build(
                item_id=entry.item_id,
                item_version_id=entry.item_version_id,
                workspace_id=entry.workspace_id,
                user_id=entry.user_id,
                manifest=build_manifest,
                chunks=artifacts,
                summary_text=summary_for_routing,
                source_revision_id=rev_id,
            )
        )

        checkpoint_status = (
            "completed"
            if build_result.state in {"VALIDATED", "ACTIVE"}
            else "failed"
        )
        await _maybe_await(
            self._store.save_backfill_checkpoint(
                workspace_id=entry.workspace_id,
                user_id=entry.user_id,
                item_id=entry.item_id,
                item_version_id=entry.item_version_id,
                manifest_fingerprint=checkpoint_key_fp,
                source_revision_id=rev_id,
                build_id=build_result.build_id,
                status=checkpoint_status,
                provenance_quality=entry.provenance_quality,
                action="staged_v2_beside_v1",
                details={
                    "build_state": build_result.state,
                    "build_manifest_fingerprint": build_manifest.manifest_fingerprint,
                    "is_reconstructed": entry.is_reconstructed,
                    "validation_errors": list(build_result.validation_errors),
                },
            )
        )

        return LegacyBackfillItemResult(
            item_id=entry.item_id,
            item_version_id=entry.item_version_id,
            classification=entry.classification,
            provenance_quality=entry.provenance_quality,
            is_reconstructed=entry.is_reconstructed,
            action="staged_v2_beside_v1",
            resumed_from_checkpoint=False,
            source_revision_id=rev_id,
            build_id=str(build_result.build_id),
            build_state=build_result.state,
            manifest_fingerprint=checkpoint_key_fp,
            preserved_title=entry.preserved_title,
            preserved_summary=entry.preserved_summary,
        )

    async def backfill_workspace(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        limit: int = 500,
        after_item_id: uuid.UUID | str | None = None,
        dry_run: bool = False,
    ) -> LegacyBackfillReport:
        """Execute resumable side-by-side backfill across a tenant's legacy items."""
        ws_id = str(as_uuid(workspace_id))
        uid = str(as_uuid(user_id))

        list_kwargs = _filter_supported_kwargs(
            self._store.list_legacy_items_for_backfill,
            {
                "workspace_id": ws_id,
                "user_id": uid,
                "limit": limit,
                "after_item_id": after_item_id,
            },
        )
        records = await _maybe_await(
            self._store.list_legacy_items_for_backfill(**list_kwargs)
        )

        results: list[LegacyBackfillItemResult] = []
        staged_count = 0
        resumed_count = 0
        file_adapter_kept_count = 0
        summary_skipped_count = 0
        deleted_skipped_count = 0
        dry_run_ready_count = 0

        for record in records:
            res = await self.process_record(record, dry_run=dry_run)
            results.append(res)
            if res.action == "staged_v2_beside_v1":
                staged_count += 1
            elif res.action == "resumed_from_checkpoint":
                resumed_count += 1
            elif res.action == "kept_on_verified_baseline_adapter":
                file_adapter_kept_count += 1
            elif res.action == "skipped_summary_not_source":
                summary_skipped_count += 1
            elif res.action == "skipped_deleted_or_superseded":
                deleted_skipped_count += 1
            elif res.action == "dry_run_ready":
                dry_run_ready_count += 1

        return LegacyBackfillReport(
            workspace_id=ws_id,
            user_id=uid,
            total_scanned=len(records),
            staged_count=staged_count,
            resumed_count=resumed_count,
            file_adapter_kept_count=file_adapter_kept_count,
            summary_skipped_count=summary_skipped_count,
            deleted_skipped_count=deleted_skipped_count,
            dry_run_ready_count=dry_run_ready_count,
            results=results,
        )

    async def rollback_generation(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        target_build_id: uuid.UUID | str,
        target_build: Mapping[str, Any] | None = None,
        expected_manifest_fingerprint: str | None = None,
        current_correction_revision: int | None = None,
        target_revision_number: int | None = None,
        deleted_source_revision_ids: Sequence[uuid.UUID | str] = (),
        target_source_revision_ids: Sequence[uuid.UUID | str] = (),
    ) -> dict[str, Any]:
        """Safely roll back to a compatible VALIDATED build without resurrecting deleted or pre-correction state."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        bid = as_uuid(target_build_id)

        deleted_set = {str(x) for x in deleted_source_revision_ids}
        target_src_set = {str(x) for x in target_source_revision_ids}

        if target_build is not None:
            state = _clean_optional_str(target_build.get("state"))
            if state is not None and state != "VALIDATED":
                raise UnsafeBuildRollbackError(
                    f"Rollback target build {bid} must be in VALIDATED state, got {state}."
                )

            build_manifest_fp = _clean_optional_str(
                target_build.get("manifest_fingerprint")
            )
            if (
                expected_manifest_fingerprint is not None
                and build_manifest_fp is not None
                and build_manifest_fp != expected_manifest_fingerprint
            ):
                raise UnsafeBuildRollbackError(
                    f"Cannot roll back to build {bid}: manifest_fingerprint mismatch "
                    f"({build_manifest_fp!r} != {expected_manifest_fingerprint!r})."
                )

            if (
                target_build.get("has_deleted_source_revision")
                or target_build.get("source_deleted_at") is not None
                or target_build.get("deleted_at") is not None
            ):
                raise UnsafeBuildRollbackError(
                    f"Cannot roll back to build {bid}: references a deleted source revision."
                )

            build_sources = target_build.get("source_revision_ids")
            if isinstance(build_sources, Sequence) and not isinstance(
                build_sources, (str, bytes)
            ):
                target_src_set.update(str(s) for s in build_sources)
            if target_build.get("source_revision_id") is not None:
                target_src_set.add(str(target_build["source_revision_id"]))

            if target_revision_number is None:
                raw_target_rev = (
                    target_build.get("revision_number")
                    if target_build.get("revision_number") is not None
                    else target_build.get("correction_revision")
                )
                if raw_target_rev is not None and not isinstance(raw_target_rev, bool):
                    target_revision_number = int(raw_target_rev)

            if current_correction_revision is None:
                raw_curr_corr = target_build.get("current_correction_revision")
                if raw_curr_corr is not None and not isinstance(raw_curr_corr, bool):
                    current_correction_revision = int(raw_curr_corr)

            if target_build.get("is_pre_correction") or target_build.get(
                "superseded_by_correction"
            ):
                raise UnsafeBuildRollbackError(
                    f"Cannot roll back to build {bid}: target references a pre-correction superseded source revision."
                )

        if target_src_set & deleted_set:
            raise UnsafeBuildRollbackError(
                f"Cannot roll back to build {bid}: references deletion tombstone source revisions "
                f"{sorted(target_src_set & deleted_set)}."
            )

        if (
            target_revision_number is not None
            and current_correction_revision is not None
            and int(target_revision_number) < int(current_correction_revision)
        ):
            raise UnsafeBuildRollbackError(
                f"Cannot roll back to build {bid}: revision_number {target_revision_number} "
                f"is older than current_correction_revision {current_correction_revision}."
            )

        rollback_kwargs = _filter_supported_kwargs(
            self._store.rollback_build_safely,
            {
                "workspace_id": ws_id,
                "user_id": uid,
                "target_build_id": bid,
                "expected_manifest_fingerprint": expected_manifest_fingerprint,
            },
        )
        result = await _maybe_await(
            self._store.rollback_build_safely(**rollback_kwargs)
        )

        if (
            expected_manifest_fingerprint is not None
            and isinstance(result, Mapping)
            and result.get("manifest_fingerprint") is not None
            and str(result.get("manifest_fingerprint")) != expected_manifest_fingerprint
        ):
            raise UnsafeBuildRollbackError(
                f"Rolled-back build {bid} manifest_fingerprint does not match expected "
                f"{expected_manifest_fingerprint!r}."
            )

        return dict(result)


__all__ = [
    "LegacyBackfillItemResult",
    "LegacyBackfillReport",
    "LegacyBackfillRunner",
    "LegacyBackfillStore",
    "LegacyInventoryEntry",
    "LegacyProvenanceQuality",
    "UnsafeBuildRollbackError",
    "classify_legacy_memory",
    "make_backfill_source_revision_id",
]
