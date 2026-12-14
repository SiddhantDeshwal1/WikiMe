"""Streaming upload staging, magic-byte validation, and safe file cleanup."""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import status
from starlette.datastructures import UploadFile
from wikime_db import compute_approx_fingerprint, compute_exact_source_sha256

from app.auth.deps import ApiError

STREAM_CHUNK_BYTES = 65536  # 64 KiB
logger = logging.getLogger(__name__)
ALLOWED_EXTENSIONS = frozenset({".pdf", ".docx", ".txt", ".md", ".markdown"})
_TEXT_EXTENSIONS = frozenset({".txt", ".md", ".markdown"})
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(slots=True, frozen=True)
class StagedUploadFile:
    """Metadata for a validated uploaded file staged inside UPLOAD_STORAGE_ROOT."""

    source_id: uuid.UUID
    original_filename: str
    declared_mime: str | None
    detected_mime: str
    byte_size: int
    sha256_hash: str
    storage_key: str
    staged_path: Path


def sanitize_filename(raw_name: str | None, fallback_ext: str = "") -> str:
    """Return a safe display filename stripped of directory components."""
    base = Path(raw_name or "upload").name.strip()
    if not base:
        base = f"upload{fallback_ext}"
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        cleaned = f"upload{fallback_ext}"
    return cleaned[:200]


def normalize_text_hash(text: str) -> str:
    """Compute approximate SHA-256 fingerprint of whitespace-normalized, case-folded text."""
    return compute_approx_fingerprint(text)


def resolve_source_path(storage_root: str | Path, storage_key: str) -> Path:
    """Resolve a relative storage_key inside storage_root with path-traversal guard."""
    root = Path(storage_root).resolve()
    candidate = (root / storage_key).resolve()
    if not candidate.is_relative_to(root) or candidate == root:
        raise ApiError(
            status_code=status.HTTP_400_BAD_REQUEST,
            code="INVALID_STORAGE_KEY",
            detail="Invalid source storage key.",
        )
    return candidate


def delete_staged_files(
    storage_root: str | Path,
    storage_keys: list[str] | tuple[str, ...],
) -> int:
    """Delete staged files safely inside storage_root and prune empty directories."""
    root = Path(storage_root).resolve()
    deleted_count = 0
    parent_dirs: set[Path] = set()

    for key in storage_keys:
        if not key:
            continue
        try:
            target = resolve_source_path(root, key)
        except ApiError:
            continue
        if target.is_file():
            try:
                target.unlink()
                deleted_count += 1
                parent_dirs.add(target.parent)
            except OSError:
                continue

    for directory in sorted(parent_dirs, key=lambda p: len(p.parts), reverse=True):
        if directory == root:
            continue
        try:
            if directory.exists() and not any(directory.iterdir()):
                directory.rmdir()
        except OSError:
            pass

    return deleted_count


def _validate_staged_file_content(
    *,
    path: Path,
    ext: str,
    original_filename: str,
    max_file_bytes: int,
) -> str:
    """Validate actual file magic bytes / structure and return authoritative MIME."""
    if path.stat().st_size == 0:
        raise ApiError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="EMPTY_FILE",
            detail=f"Uploaded file '{original_filename}' is empty.",
        )

    if ext == ".pdf":
        with path.open("rb") as fh:
            header = fh.read(5)
        if header != b"%PDF-":
            raise ApiError(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                code="INVALID_PDF_MAGIC",
                detail=f"File '{original_filename}' is not a valid PDF document.",
            )
        return "application/pdf"

    if ext == ".docx":
        try:
            if not zipfile.is_zipfile(path):
                raise ApiError(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    code="INVALID_DOCX_ARCHIVE",
                    detail=f"File '{original_filename}' is not a valid DOCX archive.",
                )
            with zipfile.ZipFile(path, "r") as zf:
                names = set(zf.namelist())
                if "word/document.xml" not in names:
                    raise ApiError(
                        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                        code="INVALID_DOCX_STRUCTURE",
                        detail=f"File '{original_filename}' is missing word/document.xml.",
                    )
                total_uncompressed = sum(info.file_size for info in zf.infolist())
                if total_uncompressed > max_file_bytes * 10:
                    raise ApiError(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        code="DOCX_ARCHIVE_TOO_LARGE",
                        detail=f"File '{original_filename}' uncompressed size exceeds limit.",
                    )
        except zipfile.BadZipFile as exc:
            raise ApiError(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                code="CORRUPT_DOCX",
                detail=f"File '{original_filename}' is a corrupted DOCX archive.",
            ) from exc
        return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    if ext in _TEXT_EXTENSIONS:
        raw_bytes = path.read_bytes()
        if b"\x00" in raw_bytes:
            raise ApiError(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                code="BINARY_CONTENT_IN_TEXT_FILE",
                detail=f"File '{original_filename}' contains NUL bytes and is not valid text.",
            )
        try:
            decoded = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ApiError(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                code="INVALID_TEXT_ENCODING",
                detail=f"File '{original_filename}' must be valid UTF-8 text.",
            ) from exc
        if not decoded.strip():
            raise ApiError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="EMPTY_FILE",
                detail=f"Uploaded file '{original_filename}' contains no text.",
            )
        return "text/markdown" if ext in {".md", ".markdown"} else "text/plain"

    raise ApiError(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        code="UNSUPPORTED_FILE_TYPE",
        detail=f"Unsupported file extension '{ext}'.",
    )


async def stream_and_validate_uploads(
    *,
    files: list[UploadFile],
    storage_root: str | Path,
    workspace_id: uuid.UUID,
    staging_batch_id: uuid.UUID,
    max_files: int,
    max_file_bytes: int,
    max_total_bytes: int,
) -> list[StagedUploadFile]:
    """Stream multipart files in 64 KiB chunks, enforcing size/count and magic bytes.

    Deletes any partial or already-staged files immediately if any check fails.
    """
    if len(files) > max_files:
        raise ApiError(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            code="TOO_MANY_FILES",
            detail=f"Maximum {max_files} files allowed per upload.",
        )

    root = Path(storage_root).resolve()
    batch_rel = Path("staging") / str(workspace_id) / str(staging_batch_id)
    batch_dir = (root / batch_rel).resolve()
    if not batch_dir.is_relative_to(root):
        raise ApiError(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            code="STORAGE_CONFIG_ERROR",
            detail="Invalid upload storage root configuration.",
        )

    staged: list[StagedUploadFile] = []
    staged_keys: list[str] = []
    total_bytes = 0

    try:
        batch_dir.mkdir(parents=True, exist_ok=True)
        for upload in files:
            raw_name = upload.filename or "upload"
            ext = Path(raw_name).suffix.lower()
            if ext not in ALLOWED_EXTENSIONS:
                raise ApiError(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    code="UNSUPPORTED_FILE_TYPE",
                    detail=(
                        f"Unsupported file type '{ext or 'unknown'}'. "
                        "Supported formats: .pdf, .docx, .txt, .md."
                    ),
                )

            safe_name = sanitize_filename(raw_name, fallback_ext=ext)
            source_id = uuid.uuid4()
            storage_key = (batch_rel / f"{source_id}{ext}").as_posix()
            target_path = resolve_source_path(root, storage_key)
            staged_keys.append(storage_key)

            hasher = hashlib.sha256()
            file_bytes = 0

            with target_path.open("wb") as out_fh:
                while True:
                    chunk = await upload.read(STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    file_bytes += len(chunk)
                    total_bytes += len(chunk)
                    if file_bytes > max_file_bytes:
                        raise ApiError(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            code="FILE_TOO_LARGE",
                            detail=(
                                f"File '{safe_name}' exceeds maximum size of "
                                f"{max_file_bytes} bytes."
                            ),
                        )
                    if total_bytes > max_total_bytes:
                        raise ApiError(
                            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                            code="TOTAL_UPLOAD_TOO_LARGE",
                            detail=(
                                f"Combined upload size exceeds maximum of "
                                f"{max_total_bytes} bytes."
                            ),
                        )
                    hasher.update(chunk)
                    out_fh.write(chunk)

            detected_mime = _validate_staged_file_content(
                path=target_path,
                ext=ext,
                original_filename=safe_name,
                max_file_bytes=max_file_bytes,
            )

            staged.append(
                StagedUploadFile(
                    source_id=source_id,
                    original_filename=safe_name,
                    declared_mime=upload.content_type,
                    detected_mime=detected_mime,
                    byte_size=file_bytes,
                    sha256_hash=hasher.hexdigest(),
                    storage_key=storage_key,
                    staged_path=target_path,
                )
            )
        return staged
    except Exception:
        delete_staged_files(root, staged_keys)
        raise
    finally:
        for upload in files:
            try:
                await upload.close()
            except Exception:
                logger.debug("Ignoring upload close error", exc_info=True)


def build_pasted_text_source_record(text: str) -> dict[str, Any]:
    """Build upload_sources row payload for inline pasted text."""
    encoded = text.encode("utf-8")
    return {
        "source_kind": "pasted_text",
        "original_filename": None,
        "declared_mime": "text/plain",
        "detected_mime": "text/plain",
        "byte_size": len(encoded),
        "sha256_hash": compute_exact_source_sha256(text),
        "storage_key": None,
        "page_count": None,
        "char_count": len(text),
        "extraction_status": "PENDING",
        "extraction_metadata": {},
    }
