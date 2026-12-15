"""V1_044 A2 separate-generation re-embedding runner and safe rollback wrapper."""

from __future__ import annotations

import inspect
import math
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from pydantic import ConfigDict, Field
from wikime_db.contracts import (
    CONTRACT_SCHEMA_VERSION,
    ProcessingManifest,
    StrictContractModel,
    compute_config_checksum,
)
from wikime_db.embedding_fingerprint import EmbeddingFingerprint
from wikime_db.hashing import compute_exact_source_sha256
from wikime_db.repositories._base import as_uuid, decode_jsonb
from wikime_db.repositories.evidence import UnsafeBuildRollbackError
from wikime_db.vector_store import (
    EMBEDDING_DIMENSION,
    BuildAwareVectorIndex,
    VectorPoint,
    make_v2_build_point_id,
)

from app.config import embedding_fingerprint_from_settings, settings
from app.nvidia.protocols import EmbeddingModel

_MAX_EMBED_BATCH_SIZE = 32


class ReembedError(RuntimeError):
    """Raised fail-closed when re-embedding validation, compatibility, or quality fails."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        build_id: uuid.UUID | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code: str = code
        self.build_id: uuid.UUID | None = build_id
        self.details: dict[str, Any] = dict(details or {})


class ReembedResult(StrictContractModel):
    """Structured outcome of a separate-generation re-embedding run."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    item_id: uuid.UUID
    item_version_id: uuid.UUID
    prior_build_id: uuid.UUID
    build_id: uuid.UUID
    manifest_fingerprint: str
    embedding_fingerprint: str
    generation_label: str
    state: str
    activated: bool
    resumed: bool
    reused_chunk_count: int = Field(ge=0)
    reused_identifier_count: int = Field(ge=0)
    embedded_chunk_batches: int = Field(ge=0)
    upserted_point_ids: list[uuid.UUID] = Field(default_factory=list)
    validation_errors: list[str] = Field(default_factory=list)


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


def _chunk_key(chunk: Mapping[str, Any]) -> str:
    return f"{as_uuid(chunk['source_revision_id'])}:{int(chunk['chunk_index'])}"


def _resolve_chunk_retrieval_text(chunk: Mapping[str, Any]) -> str:
    retrieval = str(chunk.get("retrieval_text") or "")
    if retrieval.strip():
        return retrieval
    exact = str(chunk.get("exact_text") or "")
    prefix = str(chunk.get("contextual_prefix") or "")
    if prefix.strip() and exact.strip():
        return f"{prefix}\n{exact}"
    return exact


def _normalize_chunk_row(row: Any) -> dict[str, Any]:
    data = dict(row)
    for field_name, fallback in (
        ("section_heading_path", []),
        ("source_spans", []),
    ):
        data[field_name] = decode_jsonb(data.get(field_name), default=fallback)
    return data


class ReembedGenerationRunner:
    """Resumable separate-generation re-embedding runner reusing stored PG chunks."""

    def __init__(
        self,
        *,
        evidence_repo: Any,
        vector_index: BuildAwareVectorIndex | Any,
        embedding_model: EmbeddingModel,
        target_fingerprint: EmbeddingFingerprint | None = None,
        batch_size: int = 32,
        dev_quality_validator: Callable[..., Any] | None = None,
    ) -> None:
        if evidence_repo is None:
            raise ValueError("evidence_repo must not be None.")
        if vector_index is None:
            raise ValueError("vector_index must not be None.")
        if embedding_model is None:
            raise ValueError("embedding_model must not be None.")
        if (
            isinstance(batch_size, bool)
            or int(batch_size) < 1
            or int(batch_size) > _MAX_EMBED_BATCH_SIZE
        ):
            raise ValueError(
                f"batch_size must be between 1 and {_MAX_EMBED_BATCH_SIZE}."
            )

        vec_dim = getattr(vector_index, "dimension", None)
        has_vec_dim = (
            isinstance(vec_dim, int) and not isinstance(vec_dim, bool) and vec_dim > 0
        )
        if target_fingerprint is not None:
            if has_vec_dim and target_fingerprint.dimension != int(vec_dim):
                raise ValueError(
                    f"target_fingerprint.dimension ({target_fingerprint.dimension}) "
                    f"must match vector_index.dimension ({vec_dim})."
                )
            resolved_fp = target_fingerprint
        else:
            resolved_fp = embedding_fingerprint_from_settings(
                settings,
                dimension=int(vec_dim) if has_vec_dim else EMBEDDING_DIMENSION,
            )

        self._evidence_repo = evidence_repo
        self._vector_index = vector_index
        self._embedding_model = embedding_model
        self._target_fingerprint = resolved_fp
        self._batch_size = int(batch_size)
        self._dev_quality_validator = dev_quality_validator

    @property
    def target_fingerprint(self) -> EmbeddingFingerprint:
        return self._target_fingerprint

    def _validate_vector_batch(
        self,
        raw_vectors: Any,
        *,
        expected_count: int,
        role: str,
        batch_start: int,
        build_id: uuid.UUID,
    ) -> list[list[float]]:
        expected_dim = self._target_fingerprint.dimension
        if not isinstance(raw_vectors, Sequence) or isinstance(
            raw_vectors, (str, bytes)
        ):
            raise ReembedError(
                f"Embedding provider returned invalid {role} response type.",
                code="VECTOR_CARDINALITY_MISMATCH",
                build_id=build_id,
                details={"role": role, "expected_count": expected_count},
            )
        if len(raw_vectors) != expected_count:
            raise ReembedError(
                f"Embedding cardinality mismatch for {role}: "
                f"expected {expected_count}, got {len(raw_vectors)}.",
                code="VECTOR_CARDINALITY_MISMATCH",
                build_id=build_id,
                details={
                    "role": role,
                    "expected_count": expected_count,
                    "actual_count": len(raw_vectors),
                    "batch_start": batch_start,
                },
            )

        validated: list[list[float]] = []
        for offset, raw_vec in enumerate(raw_vectors):
            item_index = batch_start + offset
            if not isinstance(raw_vec, Sequence) or isinstance(raw_vec, (str, bytes)):
                raise ReembedError(
                    f"Vector for {role}[{item_index}] is not a numeric sequence.",
                    code="VECTOR_DIMENSION_MISMATCH",
                    build_id=build_id,
                    details={"role": role, "index": item_index},
                )
            if len(raw_vec) != expected_dim:
                raise ReembedError(
                    f"Vector dimension mismatch for {role}[{item_index}]: "
                    f"expected {expected_dim}, got {len(raw_vec)}.",
                    code="VECTOR_DIMENSION_MISMATCH",
                    build_id=build_id,
                    details={
                        "role": role,
                        "index": item_index,
                        "expected_dimension": expected_dim,
                        "actual_dimension": len(raw_vec),
                    },
                )
            cleaned: list[float] = []
            for elem_idx, raw_val in enumerate(raw_vec):
                if isinstance(raw_val, bool):
                    raise ReembedError(
                        f"Vector {role}[{item_index}][{elem_idx}] contains a boolean.",
                        code="VECTOR_NON_FINITE",
                        build_id=build_id,
                        details={"role": role, "index": item_index},
                    )
                try:
                    val = float(raw_val)
                except (TypeError, ValueError) as exc:
                    raise ReembedError(
                        f"Vector {role}[{item_index}][{elem_idx}] is non-numeric.",
                        code="VECTOR_NON_FINITE",
                        build_id=build_id,
                        details={"role": role, "index": item_index},
                    ) from exc
                if not math.isfinite(val):
                    raise ReembedError(
                        f"Vector {role}[{item_index}][{elem_idx}] is non-finite ({val!r}).",
                        code="VECTOR_NON_FINITE",
                        build_id=build_id,
                        details={"role": role, "index": item_index},
                    )
                cleaned.append(val)
            validated.append(cleaned)
        return validated

    async def _embed_passage_texts(self, texts: Sequence[str]) -> Any:
        kwargs = _filter_supported_kwargs(
            self._embedding_model.embed_texts,
            {
                "input_type": self._target_fingerprint.passage_input_type,
                "model": self._target_fingerprint.model,
            },
        )
        return await _maybe_await(self._embedding_model.embed_texts(texts, **kwargs))

    async def _fail_build_safely(
        self,
        *,
        build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        failure_code: str,
        failure_message: str,
    ) -> None:
        await _maybe_await(
            self._evidence_repo.transition_build_state(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
                to_state="FAILED",
                failure_code=failure_code,
                failure_message=failure_message[:2000],
            )
        )

    async def _verify_active_source_revisions(
        self,
        *,
        source_revision_ids: Sequence[uuid.UUID],
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
    ) -> dict[uuid.UUID, dict[str, Any]]:
        get_rev = getattr(self._evidence_repo, "get_source_revision", None)
        revisions: dict[uuid.UUID, dict[str, Any]] = {}
        if not callable(get_rev):
            return revisions

        for rev_id in source_revision_ids:
            rev = await _maybe_await(
                get_rev(
                    source_revision_id=rev_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    include_deleted=False,
                )
            )
            if rev is None or rev.get("deleted_at") is not None:
                raise ReembedError(
                    f"Cannot re-embed: source revision {rev_id} is deleted or missing.",
                    code="SOURCE_REVISION_DELETED",
                    details={"source_revision_id": str(rev_id)},
                )
            revisions[rev_id] = dict(rev)
        return revisions

    def _build_target_manifest(
        self,
        *,
        active_build: Mapping[str, Any],
        source_revision_id: uuid.UUID,
        source_sha256: str,
    ) -> ProcessingManifest:
        orig = decode_jsonb(active_build.get("manifest_json"), default={})
        if not isinstance(orig, Mapping):
            orig = {}

        raw_prompts = orig.get("prompt_versions")
        prompt_versions = (
            {str(k): str(v) for k, v in raw_prompts.items() if str(v).strip()}
            if isinstance(raw_prompts, Mapping) and raw_prompts
            else {"contextualizer": "deterministic_only"}
        )

        raw_models = orig.get("model_versions")
        model_versions = (
            {str(k): str(v) for k, v in raw_models.items() if str(v).strip()}
            if isinstance(raw_models, Mapping)
            else {}
        )
        model_versions["embedding"] = self._target_fingerprint.model_version

        config_checksum = str(orig.get("config_checksum") or "").strip()
        if not config_checksum:
            config_checksum = compute_config_checksum(
                {
                    "mode": "reembed_generation",
                    "prior_build_id": str(active_build["id"]),
                    "embedding_dimension": self._target_fingerprint.dimension,
                }
            )

        return ProcessingManifest(
            schema_version=str(orig.get("schema_version") or CONTRACT_SCHEMA_VERSION),
            parser_version=str(orig.get("parser_version") or "lossless_v1"),
            tokenizer_version=str(
                orig.get("tokenizer_version") or "tiktoken-0.14.0:cl100k_base"
            ),
            chunker_version=str(
                orig.get("chunker_version") or "v2_chunker_400_600_50"
            ),
            prompt_versions=prompt_versions,
            model_versions=model_versions,
            embedding_dimension=self._target_fingerprint.dimension,
            source_revision_id=str(source_revision_id),
            source_sha256=source_sha256,
            config_checksum=config_checksum,
            embedding_generation=self._target_fingerprint.generation_fingerprint,
        )

    async def _stage_chunks_and_identifiers(
        self,
        *,
        new_build_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        active_chunks: Sequence[Mapping[str, Any]],
        active_identifiers: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        existing_new_chunks = [
            _normalize_chunk_row(row)
            for row in await _maybe_await(
                self._evidence_repo.list_build_chunks(
                    build_id=new_build_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                )
            )
        ]
        by_key: dict[str, dict[str, Any]] = {
            _chunk_key(row): row for row in existing_new_chunks
        }

        missing_chunks: list[dict[str, Any]] = []
        for chunk in active_chunks:
            key = _chunk_key(chunk)
            if key in by_key:
                continue
            chunk_rev = as_uuid(chunk["source_revision_id"])
            chunk_index = int(chunk["chunk_index"])
            point_id = make_v2_build_point_id(
                new_build_id,
                "chunk",
                chunk_rev,
                chunk_index,
            )
            missing_chunks.append(
                {
                    "source_revision_id": chunk_rev,
                    "parent_block_id": chunk.get("parent_block_id"),
                    "section_heading_path": list(
                        decode_jsonb(chunk.get("section_heading_path"), default=[])
                    ),
                    "chunk_index": chunk_index,
                    "exact_text": chunk["exact_text"],
                    "contextual_prefix": chunk.get("contextual_prefix", ""),
                    "retrieval_text": _resolve_chunk_retrieval_text(chunk),
                    "exact_token_count": int(chunk.get("exact_token_count") or 0),
                    "retrieval_token_count": int(
                        chunk.get("retrieval_token_count") or 0
                    ),
                    "source_spans": list(
                        decode_jsonb(chunk.get("source_spans"), default=[])
                    ),
                    "qdrant_point_id": point_id,
                }
            )

        if missing_chunks:
            inserted_chunks = await _maybe_await(
                self._evidence_repo.insert_build_chunks(
                    build_id=new_build_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    chunks=missing_chunks,
                )
            )
            for row in inserted_chunks:
                norm = _normalize_chunk_row(row)
                by_key[_chunk_key(norm)] = norm

        old_chunk_id_to_new_id: dict[str, uuid.UUID] = {}
        for old_chunk in active_chunks:
            key = _chunk_key(old_chunk)
            new_row = by_key.get(key)
            if new_row is not None and old_chunk.get("id") is not None:
                old_chunk_id_to_new_id[str(as_uuid(old_chunk["id"]))] = as_uuid(
                    new_row["id"]
                )

        existing_idents = await _maybe_await(
            self._evidence_repo.list_chunk_identifiers(
                build_id=new_build_id,
                workspace_id=workspace_id,
                user_id=user_id,
            )
        )
        seen_ident_keys: set[tuple[str, str, str, int, int]] = {
            (
                str(as_uuid(row["chunk_id"])),
                str(as_uuid(row["source_revision_id"])),
                str(row["exact_identifier"]),
                int(row["char_start"]),
                int(row["char_end"]),
            )
            for row in existing_idents
        }

        missing_idents: list[dict[str, Any]] = []
        for ident in active_identifiers:
            old_cid = str(as_uuid(ident["chunk_id"]))
            new_cid = old_chunk_id_to_new_id.get(old_cid)
            if new_cid is None:
                continue
            rev_id = as_uuid(ident["source_revision_id"])
            exact_ident = str(ident["exact_identifier"])
            folded_ident = str(
                ident.get("folded_identifier") or exact_ident.casefold()
            )
            char_start = int(ident["char_start"])
            char_end = int(ident["char_end"])
            dedup_key = (
                str(new_cid),
                str(rev_id),
                exact_ident,
                char_start,
                char_end,
            )
            if dedup_key in seen_ident_keys:
                continue
            seen_ident_keys.add(dedup_key)
            missing_idents.append(
                {
                    "chunk_id": new_cid,
                    "source_revision_id": rev_id,
                    "exact_identifier": exact_ident,
                    "folded_identifier": folded_ident,
                    "char_start": char_start,
                    "char_end": char_end,
                }
            )

        if missing_idents:
            await _maybe_await(
                self._evidence_repo.insert_chunk_identifiers(
                    build_id=new_build_id,
                    workspace_id=workspace_id,
                    user_id=user_id,
                    identifiers=missing_idents,
                )
            )

        ordered = sorted(
            by_key.values(),
            key=lambda row: (int(row["chunk_index"]), str(row["id"])),
        )
        return ordered

    async def _run_dev_quality_validator(
        self,
        validator: Callable[..., Any] | None,
        context: Mapping[str, Any],
    ) -> None:
        if validator is None:
            return

        bid = context["build_id"]
        try:
            sig = inspect.signature(validator)
            params = sig.parameters
        except (TypeError, ValueError):
            params = {}

        try:
            if not params:
                outcome = await _maybe_await(validator())
            elif any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            ) or any(name in context for name in params):
                kwargs = {k: v for k, v in context.items() if k in params}
                if any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
                ):
                    kwargs = dict(context)
                outcome = await _maybe_await(validator(**kwargs))
            else:
                outcome = await _maybe_await(validator(dict(context)))
        except Exception as exc:
            raise ReembedError(
                f"Dev quality validator failed: {exc}",
                code="DEV_QUALITY_VALIDATION_FAILED",
                build_id=bid,
                details={"error": str(exc)},
            ) from exc

        if outcome is False:
            raise ReembedError(
                "Dev quality validator returned False.",
                code="DEV_QUALITY_VALIDATION_FAILED",
                build_id=bid,
            )

    async def _validate_staged_coverage(
        self,
        *,
        build_id: uuid.UUID,
        item_id: uuid.UUID,
        item_version_id: uuid.UUID,
        workspace_id: uuid.UUID,
        user_id: uuid.UUID,
        expected_chunk_count: int,
        expected_identifier_count: int,
        expected_point_ids: Sequence[uuid.UUID],
        expected_status: str = "BUILDING",
    ) -> list[str]:
        errors: list[str] = []
        pg_chunks = await _maybe_await(
            self._evidence_repo.list_build_chunks(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
            )
        )
        if len(pg_chunks) != expected_chunk_count:
            errors.append(
                f"PG chunk count mismatch: expected {expected_chunk_count}, found {len(pg_chunks)}."
            )

        pg_idents = await _maybe_await(
            self._evidence_repo.list_chunk_identifiers(
                build_id=build_id,
                workspace_id=workspace_id,
                user_id=user_id,
            )
        )
        if len(pg_idents) != expected_identifier_count:
            errors.append(
                f"PG identifier count mismatch: expected {expected_identifier_count}, found {len(pg_idents)}."
            )

        qdrant_count = int(
            await _maybe_await(
                self._vector_index.count_build_points(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    build_id=build_id,
                    status=expected_status,
                )
            )
        )
        if qdrant_count != len(expected_point_ids):
            errors.append(
                f"Qdrant {expected_status} point count mismatch: "
                f"expected {len(expected_point_ids)}, found {qdrant_count}."
            )

        retrieve_fn = getattr(self._vector_index, "retrieve_points_by_ids", None)
        if callable(retrieve_fn) and expected_point_ids:
            sig = inspect.signature(retrieve_fn)
            params = sig.parameters
            kwargs: dict[str, Any] = {"point_ids": list(expected_point_ids)}
            if "with_payload" in params:
                kwargs["with_payload"] = True
            if "with_vectors" in params:
                kwargs["with_vectors"] = False
            retrieved = await _maybe_await(retrieve_fn(**kwargs))
            by_id: dict[str, dict[str, Any]] = {}
            for hit in retrieved or []:
                if isinstance(hit, Mapping):
                    pid = str(hit.get("point_id") or hit.get("id") or "")
                    payload = dict(hit.get("payload") or {})
                else:
                    pid = str(getattr(hit, "point_id", None) or getattr(hit, "id", "") or "")
                    payload = dict(getattr(hit, "payload", None) or {})
                if pid:
                    by_id[pid] = payload

            missing_ids = [
                str(pid) for pid in expected_point_ids if str(pid) not in by_id
            ]
            if missing_ids:
                errors.append(
                    f"Missing Qdrant points for build {build_id}: {missing_ids[:5]}"
                )
            for pid in expected_point_ids:
                payload = by_id.get(str(pid))
                if payload is None:
                    continue
                for key, expected_val in (
                    ("build_id", str(build_id)),
                    ("workspace_id", str(workspace_id)),
                    ("user_id", str(user_id)),
                    ("item_id", str(item_id)),
                    ("item_version_id", str(item_version_id)),
                    ("status", expected_status),
                ):
                    if str(payload.get(key)) != expected_val:
                        errors.append(
                            f"Qdrant point {pid} payload '{key}' mismatch: "
                            f"expected {expected_val!r}, got {payload.get(key)!r}."
                        )

        return errors

    async def reembed_item(
        self,
        *,
        item_id: uuid.UUID | str,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        activate: bool = True,
        dev_quality_validator: Callable[..., Any] | None = None,
    ) -> ReembedResult:
        """Re-embed an indexed item into a separate generation build with resumable batch checkpoints."""
        iid = as_uuid(item_id)
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)

        active_build = await _maybe_await(
            self._evidence_repo.get_active_index_build(
                item_id=iid,
                workspace_id=ws_id,
                user_id=uid,
            )
        )
        if active_build is None:
            raise ReembedError(
                f"No active index build found for item {iid}.",
                code="ACTIVE_BUILD_NOT_FOUND",
                details={"item_id": str(iid)},
            )

        prior_bid = as_uuid(active_build["id"])
        ver_id = as_uuid(active_build["item_version_id"])

        summary_text = str(
            await _maybe_await(
                self._evidence_repo.get_item_version_summary(
                    item_version_id=ver_id,
                    workspace_id=ws_id,
                    user_id=uid,
                )
            )
            or ""
        )
        resolved_summary = summary_text.strip()

        active_chunks = [
            _normalize_chunk_row(row)
            for row in await _maybe_await(
                self._evidence_repo.list_build_chunks(
                    build_id=prior_bid,
                    workspace_id=ws_id,
                    user_id=uid,
                )
            )
        ]
        active_identifiers = list(
            await _maybe_await(
                self._evidence_repo.list_chunk_identifiers(
                    build_id=prior_bid,
                    workspace_id=ws_id,
                    user_id=uid,
                )
            )
        )

        orig_manifest = decode_jsonb(active_build.get("manifest_json"), default={})
        if not isinstance(orig_manifest, Mapping):
            orig_manifest = {}

        rev_ids: list[uuid.UUID] = []
        raw_manifest_rev = orig_manifest.get("source_revision_id")
        if raw_manifest_rev is not None and str(raw_manifest_rev).strip():
            rev_ids.append(as_uuid(raw_manifest_rev))
        for chunk in active_chunks:
            cid_rev = as_uuid(chunk["source_revision_id"])
            if cid_rev not in rev_ids:
                rev_ids.append(cid_rev)

        if not rev_ids:
            raise ReembedError(
                f"Active build {prior_bid} has no source_revision_id.",
                code="SOURCE_REVISION_MISSING",
                details={"build_id": str(prior_bid)},
            )

        revisions = await self._verify_active_source_revisions(
            source_revision_ids=rev_ids,
            workspace_id=ws_id,
            user_id=uid,
        )
        primary_rev_id = rev_ids[0]
        raw_sha = str(orig_manifest.get("source_sha256") or "").strip()
        if len(raw_sha) == 64:
            source_sha256 = raw_sha
        elif primary_rev_id in revisions and revisions[primary_rev_id].get(
            "exact_sha256"
        ):
            source_sha256 = str(revisions[primary_rev_id]["exact_sha256"])
        else:
            joined = "\n".join(
                str(chunk.get("exact_text") or "") for chunk in active_chunks
            )
            source_sha256 = compute_exact_source_sha256(joined)

        target_manifest = self._build_target_manifest(
            active_build=active_build,
            source_revision_id=primary_rev_id,
            source_sha256=source_sha256,
        )
        manifest_json = target_manifest.model_dump(mode="json")
        manifest_json["embedding"] = self._target_fingerprint.to_manifest_dict()

        existing = await _maybe_await(
            self._evidence_repo.find_index_build_by_manifest(
                item_id=iid,
                item_version_id=ver_id,
                workspace_id=ws_id,
                user_id=uid,
                manifest_fingerprint=target_manifest.manifest_fingerprint,
                states=("PENDING", "BUILDING", "VALIDATED", "ACTIVE"),
            )
        )

        resumed = existing is not None
        if existing is None:
            build = await _maybe_await(
                self._evidence_repo.create_index_build(
                    item_id=iid,
                    item_version_id=ver_id,
                    workspace_id=ws_id,
                    user_id=uid,
                    manifest_fingerprint=target_manifest.manifest_fingerprint,
                    manifest_json=manifest_json,
                    expected_summary_count=1 if resolved_summary else 0,
                    expected_chunk_count=len(active_chunks),
                    expected_identifier_count=len(active_identifiers),
                    embedding_fingerprint=self._target_fingerprint.generation_fingerprint,
                    generation_label=self._target_fingerprint.generation_label,
                )
            )
            build = await _maybe_await(
                self._evidence_repo.transition_build_state(
                    build_id=build["id"],
                    workspace_id=ws_id,
                    user_id=uid,
                    to_state="BUILDING",
                )
            )
        else:
            build = dict(existing)
            build["manifest_json"] = decode_jsonb(
                build.get("manifest_json"), default={}
            )
            if build["state"] == "PENDING":
                build = await _maybe_await(
                    self._evidence_repo.transition_build_state(
                        build_id=build["id"],
                        workspace_id=ws_id,
                        user_id=uid,
                        to_state="BUILDING",
                    )
                )

        new_bid = as_uuid(build["id"])
        expected_point_ids: list[uuid.UUID] = [
            make_v2_build_point_id(
                new_bid,
                "chunk",
                chunk["source_revision_id"],
                int(chunk["chunk_index"]),
            )
            for chunk in active_chunks
        ]
        summary_point_id = (
            make_v2_build_point_id(new_bid, "summary", primary_rev_id, "summary")
            if resolved_summary
            else None
        )
        if summary_point_id is not None:
            expected_point_ids.append(summary_point_id)

        if build["state"] == "ACTIVE":
            return ReembedResult(
                item_id=iid,
                item_version_id=ver_id,
                prior_build_id=prior_bid,
                build_id=new_bid,
                manifest_fingerprint=target_manifest.manifest_fingerprint,
                embedding_fingerprint=self._target_fingerprint.generation_fingerprint,
                generation_label=self._target_fingerprint.generation_label,
                state="ACTIVE",
                activated=True,
                resumed=True,
                reused_chunk_count=len(active_chunks),
                reused_identifier_count=len(active_identifiers),
                embedded_chunk_batches=0,
                upserted_point_ids=expected_point_ids,
            )

        validator = (
            dev_quality_validator
            if dev_quality_validator is not None
            else self._dev_quality_validator
        )
        embedded_batches = 0

        if build["state"] == "BUILDING":
            staged_chunks = await self._stage_chunks_and_identifiers(
                new_build_id=new_bid,
                workspace_id=ws_id,
                user_id=uid,
                active_chunks=active_chunks,
                active_identifiers=active_identifiers,
            )

            build_manifest = decode_jsonb(build.get("manifest_json"), default={})
            checkpoint = (
                dict(build_manifest.get("reembed_checkpoint") or {})
                if isinstance(build_manifest, Mapping)
                else {}
            )
            completed_keys: set[str] = {
                str(k) for k in (checkpoint.get("completed_chunk_keys") or ())
            }
            summary_completed = bool(checkpoint.get("summary_completed", False))
            completed_batches = int(checkpoint.get("completed_batches", 0) or 0)

            pending_chunks = [
                chunk for chunk in staged_chunks if _chunk_key(chunk) not in completed_keys
            ]

            for start in range(0, len(pending_chunks), self._batch_size):
                batch = pending_chunks[start : start + self._batch_size]
                texts: list[str] = []
                for chunk in batch:
                    text = _resolve_chunk_retrieval_text(chunk)
                    if not text.strip():
                        err = ReembedError(
                            f"Chunk {chunk['chunk_index']} has empty retrieval_text.",
                            code="EMPTY_RETRIEVAL_TEXT",
                            build_id=new_bid,
                        )
                        await self._fail_build_safely(
                            build_id=new_bid,
                            workspace_id=ws_id,
                            user_id=uid,
                            failure_code=err.code,
                            failure_message=str(err),
                        )
                        raise err
                    texts.append(text)

                raw_batch = await self._embed_passage_texts(texts)
                try:
                    vectors = self._validate_vector_batch(
                        raw_batch,
                        expected_count=len(batch),
                        role="chunk",
                        batch_start=start,
                        build_id=new_bid,
                    )
                except ReembedError as exc:
                    await self._fail_build_safely(
                        build_id=new_bid,
                        workspace_id=ws_id,
                        user_id=uid,
                        failure_code=exc.code,
                        failure_message=str(exc),
                    )
                    raise

                points: list[VectorPoint] = []
                for chunk, vector in zip(batch, vectors, strict=True):
                    chunk_rev = as_uuid(chunk["source_revision_id"])
                    chunk_idx = int(chunk["chunk_index"])
                    pid = make_v2_build_point_id(new_bid, "chunk", chunk_rev, chunk_idx)
                    points.append(
                        VectorPoint(
                            item_id=iid,
                            item_version_id=ver_id,
                            workspace_id=ws_id,
                            user_id=uid,
                            vector_role="chunk",
                            vector=vector,
                            status="BUILDING",
                            chunk_index=chunk_idx,
                            point_id=pid,
                            build_id=str(new_bid),
                            source_revision_id=str(chunk_rev),
                            payload={
                                "manifest_fingerprint": target_manifest.manifest_fingerprint,
                                "embedding_fingerprint": self._target_fingerprint.generation_fingerprint,
                                "chunk_id": str(chunk["id"]),
                            },
                        )
                    )

                await self._vector_index.upsert_version_points(points=points)
                embedded_batches += 1
                completed_batches += 1
                for chunk in batch:
                    completed_keys.add(_chunk_key(chunk))

                build = await _maybe_await(
                    self._evidence_repo.merge_build_manifest_section(
                        build_id=new_bid,
                        workspace_id=ws_id,
                        user_id=uid,
                        section="reembed_checkpoint",
                        patch={
                            "completed_chunk_keys": sorted(completed_keys),
                            "completed_batches": completed_batches,
                            "total_chunks": len(staged_chunks),
                            "summary_completed": summary_completed,
                            "embedding_fingerprint": self._target_fingerprint.generation_fingerprint,
                        },
                    )
                )

            if (
                resolved_summary
                and summary_point_id is not None
                and not summary_completed
            ):
                raw_summary = await self._embed_passage_texts([resolved_summary])
                try:
                    summary_vectors = self._validate_vector_batch(
                        raw_summary,
                        expected_count=1,
                        role="summary",
                        batch_start=0,
                        build_id=new_bid,
                    )
                except ReembedError as exc:
                    await self._fail_build_safely(
                        build_id=new_bid,
                        workspace_id=ws_id,
                        user_id=uid,
                        failure_code=exc.code,
                        failure_message=str(exc),
                    )
                    raise

                await self._vector_index.upsert_version_points(
                    points=[
                        VectorPoint(
                            item_id=iid,
                            item_version_id=ver_id,
                            workspace_id=ws_id,
                            user_id=uid,
                            vector_role="summary",
                            vector=summary_vectors[0],
                            status="BUILDING",
                            chunk_index=None,
                            point_id=summary_point_id,
                            build_id=str(new_bid),
                            source_revision_id=str(primary_rev_id),
                            payload={
                                "manifest_fingerprint": target_manifest.manifest_fingerprint,
                                "embedding_fingerprint": self._target_fingerprint.generation_fingerprint,
                            },
                        )
                    ]
                )
                summary_completed = True
                build = await _maybe_await(
                    self._evidence_repo.merge_build_manifest_section(
                        build_id=new_bid,
                        workspace_id=ws_id,
                        user_id=uid,
                        section="reembed_checkpoint",
                        patch={
                            "completed_chunk_keys": sorted(completed_keys),
                            "completed_batches": completed_batches,
                            "total_chunks": len(staged_chunks),
                            "summary_completed": True,
                            "embedding_fingerprint": self._target_fingerprint.generation_fingerprint,
                        },
                    )
                )

            validation_errors = await self._validate_staged_coverage(
                build_id=new_bid,
                item_id=iid,
                item_version_id=ver_id,
                workspace_id=ws_id,
                user_id=uid,
                expected_chunk_count=len(active_chunks),
                expected_identifier_count=len(active_identifiers),
                expected_point_ids=expected_point_ids,
                expected_status="BUILDING",
            )
            if validation_errors:
                msg = "; ".join(validation_errors)
                await self._fail_build_safely(
                    build_id=new_bid,
                    workspace_id=ws_id,
                    user_id=uid,
                    failure_code="BUILD_VALIDATION_FAILED",
                    failure_message=msg,
                )
                raise ReembedError(
                    msg,
                    code="BUILD_VALIDATION_FAILED",
                    build_id=new_bid,
                    details={"validation_errors": validation_errors},
                )

            try:
                await self._run_dev_quality_validator(
                    validator,
                    {
                        "build_id": new_bid,
                        "item_id": iid,
                        "item_version_id": ver_id,
                        "workspace_id": ws_id,
                        "user_id": uid,
                        "target_fingerprint": self._target_fingerprint,
                        "build": build,
                        "chunks": staged_chunks,
                        "vector_index": self._vector_index,
                        "evidence_repo": self._evidence_repo,
                    },
                )
            except ReembedError as exc:
                await self._fail_build_safely(
                    build_id=new_bid,
                    workspace_id=ws_id,
                    user_id=uid,
                    failure_code=exc.code,
                    failure_message=str(exc),
                )
                raise

            build = await _maybe_await(
                self._evidence_repo.transition_build_state(
                    build_id=new_bid,
                    workspace_id=ws_id,
                    user_id=uid,
                    to_state="VALIDATED",
                )
            )
        elif build["state"] == "VALIDATED" and validator is not None:
            staged_chunks = [
                _normalize_chunk_row(row)
                for row in await _maybe_await(
                    self._evidence_repo.list_build_chunks(
                        build_id=new_bid,
                        workspace_id=ws_id,
                        user_id=uid,
                    )
                )
            ]
            try:
                await self._run_dev_quality_validator(
                    validator,
                    {
                        "build_id": new_bid,
                        "item_id": iid,
                        "item_version_id": ver_id,
                        "workspace_id": ws_id,
                        "user_id": uid,
                        "target_fingerprint": self._target_fingerprint,
                        "build": build,
                        "chunks": staged_chunks,
                        "vector_index": self._vector_index,
                        "evidence_repo": self._evidence_repo,
                    },
                )
            except ReembedError as exc:
                await self._fail_build_safely(
                    build_id=new_bid,
                    workspace_id=ws_id,
                    user_id=uid,
                    failure_code=exc.code,
                    failure_message=str(exc),
                )
                raise

        activated = False
        final_state = str(build["state"])
        if activate:
            activated_build = await _maybe_await(
                self._evidence_repo.activate_build(
                    build_id=new_bid,
                    workspace_id=ws_id,
                    user_id=uid,
                )
            )
            final_state = str(activated_build["state"])
            activated = final_state == "ACTIVE"

            await _maybe_await(
                self._vector_index.set_build_points_status(
                    workspace_id=ws_id,
                    user_id=uid,
                    build_id=new_bid,
                    status="INDEXED",
                )
            )
            if prior_bid != new_bid:
                await _maybe_await(
                    self._vector_index.set_build_points_status(
                        workspace_id=ws_id,
                        user_id=uid,
                        build_id=prior_bid,
                        status="VALIDATED",
                    )
                )

        return ReembedResult(
            item_id=iid,
            item_version_id=ver_id,
            prior_build_id=prior_bid,
            build_id=new_bid,
            manifest_fingerprint=target_manifest.manifest_fingerprint,
            embedding_fingerprint=self._target_fingerprint.generation_fingerprint,
            generation_label=self._target_fingerprint.generation_label,
            state=final_state,
            activated=activated,
            resumed=resumed,
            reused_chunk_count=len(active_chunks),
            reused_identifier_count=len(active_identifiers),
            embedded_chunk_batches=embedded_batches,
            upserted_point_ids=expected_point_ids,
        )

    async def rollback_generation(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        target_build_id: uuid.UUID | str,
        expected_manifest_fingerprint: str | None = None,
    ) -> dict[str, Any]:
        """Safely roll back an item to a prior compatible build, refusing deleted/superseded revisions."""
        ws_id = as_uuid(workspace_id)
        uid = as_uuid(user_id)
        bid = as_uuid(target_build_id)

        previous_active_build_id: uuid.UUID | None = None
        get_build = getattr(self._evidence_repo, "get_index_build", None)
        get_active = getattr(self._evidence_repo, "get_active_index_build", None)
        if callable(get_build) and callable(get_active):
            target_row = await _maybe_await(
                get_build(build_id=bid, workspace_id=ws_id, user_id=uid)
            )
            if target_row is not None:
                active_row = await _maybe_await(
                    get_active(
                        item_id=target_row["item_id"],
                        workspace_id=ws_id,
                        user_id=uid,
                    )
                )
                if active_row is not None:
                    previous_active_build_id = as_uuid(active_row["id"])

        rolled = await _maybe_await(
            self._evidence_repo.rollback_build_safely(
                workspace_id=ws_id,
                user_id=uid,
                target_build_id=bid,
                expected_manifest_fingerprint=expected_manifest_fingerprint,
            )
        )

        set_status = getattr(self._vector_index, "set_build_points_status", None)
        if callable(set_status):
            await _maybe_await(
                set_status(
                    workspace_id=ws_id,
                    user_id=uid,
                    build_id=bid,
                    status="INDEXED",
                )
            )
            if (
                previous_active_build_id is not None
                and previous_active_build_id != bid
            ):
                await _maybe_await(
                    set_status(
                        workspace_id=ws_id,
                        user_id=uid,
                        build_id=previous_active_build_id,
                        status="VALIDATED",
                    )
                )

        return dict(rolled)


__all__ = [
    "ReembedError",
    "ReembedGenerationRunner",
    "ReembedResult",
    "UnsafeBuildRollbackError",
]
