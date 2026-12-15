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
ALLOWED_FILENAMES: tuple[str, ...] = ("Dockerfile", "Makefile")
_ALLOWED_FILENAME_MAP: dict[str, tuple[str, str]] = {
    "dockerfile": ("Dockerfile", "dockerfile"),
    "makefile": ("Makefile", "makefile"),
}
_TEXT_MIME_BY_EXTENSION: dict[str, str] = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
    ".mdx": "text/markdown",
    ".rst": "text/x-rst",
    ".log": "text/plain",
    ".py": "text/x-python",
    ".js": "text/javascript",
    ".jsx": "text/jsx",
    ".mjs": "text/javascript",
    ".cjs": "text/javascript",
    ".ts": "text/typescript",
    ".tsx": "text/tsx",
    ".java": "text/x-java-source",
    ".c": "text/x-c",
    ".h": "text/x-c",
    ".cpp": "text/x-c++",
    ".hpp": "text/x-c++",
    ".cs": "text/x-csharp",
    ".go": "text/x-go",
    ".rs": "text/x-rust",
    ".rb": "text/x-ruby",
    ".php": "text/x-php",
    ".swift": "text/x-swift",
    ".kt": "text/x-kotlin",
    ".kts": "text/x-kotlin",
    ".scala": "text/x-scala",
    ".sh": "text/x-shellscript",
    ".bash": "text/x-shellscript",
    ".zsh": "text/x-shellscript",
    ".sql": "application/sql",
    ".html": "text/html",
    ".htm": "text/html",
    ".css": "text/css",
    ".scss": "text/x-scss",
    ".json": "application/json",
    ".jsonl": "application/x-ndjson",
    ".yaml": "application/yaml",
    ".yml": "application/yaml",
    ".toml": "application/toml",
    ".ini": "text/plain",
    ".cfg": "text/plain",
    ".xml": "application/xml",
    ".csv": "text/csv",
    ".tsv": "text/tab-separated-values",
}
_LANGUAGE_BY_EXTENSION: dict[str, str] = {
    ".pdf": "pdf",
    ".docx": "docx",
    ".txt": "text",
    ".md": "markdown",
    ".markdown": "markdown",
    ".mdx": "mdx",
    ".rst": "rst",
    ".log": "log",
    ".py": "python",
    ".js": "javascript",
    ".jsx": "jsx",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "tsx",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cs": "csharp",
    ".go": "go",
    ".rs": "rust",
    ".rb": "ruby",
    ".php": "php",
    ".swift": "swift",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".scala": "scala",
    ".sh": "shell",
    ".bash": "bash",
    ".zsh": "zsh",
    ".sql": "sql",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".json": "json",
    ".jsonl": "jsonl",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
    ".cfg": "ini",
    ".xml": "xml",
    ".csv": "csv",
    ".tsv": "tsv",
}
_TEXT_EXTENSIONS = frozenset(_TEXT_MIME_BY_EXTENSION.keys())
ALLOWED_EXTENSIONS = frozenset({".pdf", ".docx", *_TEXT_EXTENSIONS})
_ALLOWED_CONTROL_BYTES = frozenset({9, 10, 11, 12, 13})  # \t, \n, \v, \f, \r
_BINARY_SIGNATURES: tuple[bytes, ...] = (
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"\x7fELF",
    b"PK\x03\x04",
    b"PK\x05\x06",
)
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def get_mime_hints() -> dict[str, str]:
    """Return sorted extension and special-filename MIME hints for capabilities."""
    hints: dict[str, str] = {
        ".pdf": "application/pdf",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }
    hints.update(_TEXT_MIME_BY_EXTENSION)
    for canonical_name in ALLOWED_FILENAMES:
        hints[canonical_name] = "text/plain"
    return {k: hints[k] for k in sorted(hints.keys())}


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
    source_extension: str | None = None
    language: str | None = None


def sanitize_filename(raw_name: str | None, fallback_ext: str = "") -> str:
    """Return a safe display filename stripped of directory components."""
    normalized = (raw_name or "upload").replace("\\", "/")
    base = Path(normalized).name.strip()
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


def _has_disallowed_binary_bytes(raw_bytes: bytes) -> str | None:
    """Detect binary signatures, NUL bytes, or disallowed control characters."""
    if raw_bytes.startswith(_BINARY_SIGNATURES):
        return "binary signature"
    if raw_bytes.startswith(b"MZ") and (
        len(raw_bytes) == 2
        or any(
            (b < 32 and b not in _ALLOWED_CONTROL_BYTES) or b >= 127
            for b in raw_bytes[2:64]
        )
    ):
        return "binary signature"
    if b"\x00" in raw_bytes:
        return "NUL bytes"
    if any(b < 32 and b not in _ALLOWED_CONTROL_BYTES for b in raw_bytes):
        return "disallowed binary control bytes"
    return None


def _validate_staged_file_content(
    *,
    path: Path,
    ext: str,
    special_filename: str | None,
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

    if ext in _TEXT_EXTENSIONS or special_filename is not None:
        raw_bytes = path.read_bytes()
        binary_reason = _has_disallowed_binary_bytes(raw_bytes)
        if binary_reason is not None:
            raise ApiError(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                code="BINARY_CONTENT_IN_TEXT_FILE",
                detail=f"File '{original_filename}' contains {binary_reason} and is not valid text.",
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
        if special_filename is not None:
            return "text/plain"
        return _TEXT_MIME_BY_EXTENSION.get(ext, "text/plain")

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
            base_name = Path(raw_name.replace("\\", "/")).name.strip()
            ext = Path(base_name).suffix.lower()
            special_entry = (
                _ALLOWED_FILENAME_MAP.get(base_name.lower()) if ext == "" else None
            )
            if ext not in ALLOWED_EXTENSIONS and special_entry is None:
                raise ApiError(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    code="UNSUPPORTED_FILE_TYPE",
                    detail=(
                        f"Unsupported file type '{ext or base_name or 'unknown'}'. "
                        "Supported formats include PDF, DOCX, Markdown, text, code, and config files."
                    ),
                )

            if special_entry is not None:
                safe_name, language = special_entry
                storage_ext = f".{language}"
                source_extension = ""
            else:
                safe_name = sanitize_filename(raw_name, fallback_ext=ext)
                storage_ext = ext
                source_extension = ext
                language = _LANGUAGE_BY_EXTENSION.get(ext)

            source_id = uuid.uuid4()
            storage_key = (batch_rel / f"{source_id}{storage_ext}").as_posix()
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
                special_filename=special_entry[0] if special_entry is not None else None,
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
                    source_extension=source_extension,
                    language=language,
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
