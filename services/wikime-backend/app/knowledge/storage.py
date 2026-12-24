"""Streaming upload staging, magic-byte validation, and safe file cleanup."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import uuid
import zipfile
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import status
from starlette.datastructures import UploadFile
from wikime_db import compute_approx_fingerprint, compute_exact_source_sha256

from app.auth.deps import ApiError

STREAM_CHUNK_BYTES = 65536  # 64 KiB
DEFAULT_MAX_SOURCE_CHARS = 200_000
MAX_DOCX_DOCUMENT_XML_BYTES = 20 * 1024 * 1024  # 20 MiB
MAX_DOCX_TOTAL_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MiB
MAX_DOCX_COMPRESSION_RATIO = 100.0
MAX_DOCX_ARCHIVE_ENTRIES = 500
MAX_DOCX_XML_SCAN_BYTES = 20 * 1024 * 1024  # 20 MiB per XML/RELS entry
_MAX_FILENAME_LENGTH = 200
_XXE_FORBIDDEN_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_XXE_TAIL_BYTES = 32
logger = logging.getLogger(__name__)


class UploadValidationError(ApiError):
    """Typed upload validation error compatible with FastAPI ApiError handling."""


def validate_pasted_text_limit(
    text: str | None,
    max_chars: int = DEFAULT_MAX_SOURCE_CHARS,
) -> None:
    """Reject pasted text exceeding max_chars with HTTP 413 TEXT_TOO_LARGE."""
    if text is not None and len(text) > max_chars:
        raise UploadValidationError(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            code="TEXT_TOO_LARGE",
            detail=(
                f"Pasted text exceeds maximum length of {max_chars} characters."
            ),
        )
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
    b"%PDF-",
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
    if len(cleaned) <= _MAX_FILENAME_LENGTH:
        return cleaned
    ext = Path(cleaned).suffix
    if ext and len(ext) < _MAX_FILENAME_LENGTH:
        stem = cleaned[: -len(ext)]
        return f"{stem[: _MAX_FILENAME_LENGTH - len(ext)]}{ext}"
    return cleaned[:_MAX_FILENAME_LENGTH]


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


def _is_unsafe_zip_entry_name(name: str) -> bool:
    """Detect path traversal, absolute paths, drive prefixes, or NULs in ZIP members."""
    if not name or "\x00" in name:
        return True
    normalized = name.replace("\\", "/")
    if normalized.startswith("/"):
        return True
    if len(normalized) >= 2 and normalized[1] == ":" and normalized[0].isalpha():
        return True
    parts = normalized.split("/")
    return any(part == ".." for part in parts)


def _validate_docx_archive(
    *,
    path: Path,
    original_filename: str,
) -> str:
    """Validate DOCX ZIP container against bombs, path traversal, and XML XXE."""
    try:
        if not zipfile.is_zipfile(path):
            raise UploadValidationError(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                code="INVALID_DOCX_ARCHIVE",
                detail=f"File '{original_filename}' is not a valid DOCX archive.",
            )
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCX_ARCHIVE_ENTRIES:
                raise UploadValidationError(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    code="DOCX_TOO_MANY_ENTRIES",
                    detail=(
                        f"File '{original_filename}' exceeds maximum of "
                        f"{MAX_DOCX_ARCHIVE_ENTRIES} archive entries."
                    ),
                )

            names: set[str] = set()
            total_uncompressed = 0
            total_compressed = 0

            for info in infos:
                if _is_unsafe_zip_entry_name(info.filename):
                    raise UploadValidationError(
                        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                        code="INVALID_DOCX_PATH",
                        detail=(
                            f"File '{original_filename}' contains an unsafe archive path."
                        ),
                    )
                names.add(info.filename)
                file_size = max(0, info.file_size)
                compress_size = max(0, info.compress_size)
                total_uncompressed += file_size
                total_compressed += compress_size

                if (
                    info.filename == "word/document.xml"
                    and file_size > MAX_DOCX_DOCUMENT_XML_BYTES
                ):
                    raise UploadValidationError(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        code="DOCX_ARCHIVE_TOO_LARGE",
                        detail=(
                            f"File '{original_filename}' word/document.xml exceeds "
                            "20 MiB uncompressed safety limit."
                        ),
                    )

                if compress_size == 0 and file_size > 0:
                    raise UploadValidationError(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        code="DOCX_ZIP_BOMB",
                        detail=(
                            f"File '{original_filename}' contains a suspicious "
                            "zero-compressed-size archive entry."
                        ),
                    )

                if (
                    compress_size > 0
                    and (file_size / compress_size) > MAX_DOCX_COMPRESSION_RATIO
                ):
                    raise UploadValidationError(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        code="DOCX_ZIP_BOMB",
                        detail=(
                            f"File '{original_filename}' compression ratio exceeds "
                            "100:1 safety limit."
                        ),
                    )

            if "word/document.xml" not in names:
                raise UploadValidationError(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    code="INVALID_DOCX_STRUCTURE",
                    detail=f"File '{original_filename}' is missing word/document.xml.",
                )

            if total_uncompressed > MAX_DOCX_TOTAL_UNCOMPRESSED_BYTES:
                raise UploadValidationError(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    code="DOCX_ARCHIVE_TOO_LARGE",
                    detail=f"File '{original_filename}' uncompressed size exceeds 50 MiB limit.",
                )

            if (
                total_compressed > 0
                and total_uncompressed > 1024 * 1024
                and (total_uncompressed / total_compressed) > MAX_DOCX_COMPRESSION_RATIO
            ):
                raise UploadValidationError(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    code="DOCX_ZIP_BOMB",
                    detail=(
                        f"File '{original_filename}' aggregate compression ratio "
                        "exceeds 100:1 safety limit."
                    ),
                )

            # Bounded streaming read of word/document.xml and all .xml/.rels entries
            # (never trust forged central-directory file_size headers; block XXE/billion-laughs).
            actual_total_bytes = 0
            for info in infos:
                lower_name = info.filename.lower()
                is_doc_xml = info.filename == "word/document.xml"
                is_xml_like = is_doc_xml or lower_name.endswith((".xml", ".rels"))
                if not is_xml_like or info.is_dir():
                    continue

                entry_limit = (
                    MAX_DOCX_DOCUMENT_XML_BYTES
                    if is_doc_xml
                    else MAX_DOCX_XML_SCAN_BYTES
                )
                entry_actual = 0
                tail = b""
                with zf.open(info, "r") as member:
                    while True:
                        chunk = member.read(STREAM_CHUNK_BYTES)
                        if not chunk:
                            break
                        entry_actual += len(chunk)
                        actual_total_bytes += len(chunk)
                        if entry_actual > entry_limit:
                            raise UploadValidationError(
                                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                                code="DOCX_ARCHIVE_TOO_LARGE",
                                detail=(
                                    f"File '{original_filename}' actual decompressed size "
                                    f"for '{info.filename}' exceeds safety limit."
                                ),
                            )
                        if actual_total_bytes > MAX_DOCX_TOTAL_UNCOMPRESSED_BYTES:
                            raise UploadValidationError(
                                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                                code="DOCX_ARCHIVE_TOO_LARGE",
                                detail=(
                                    f"File '{original_filename}' actual uncompressed size "
                                    "exceeds 50 MiB limit."
                                ),
                            )
                        if (
                            info.compress_size > 0
                            and entry_actual > 1024 * 1024
                            and (entry_actual / info.compress_size)
                            > MAX_DOCX_COMPRESSION_RATIO
                        ):
                            raise UploadValidationError(
                                status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                                code="DOCX_ZIP_BOMB",
                                detail=(
                                    f"File '{original_filename}' actual compression ratio "
                                    "exceeds 100:1 safety limit."
                                ),
                            )
                        window = tail + chunk
                        if _XXE_FORBIDDEN_RE.search(window):
                            raise UploadValidationError(
                                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                                code="DOCX_UNSAFE_XML",
                                detail=(
                                    f"File '{original_filename}' contains forbidden XML "
                                    "DTD/ENTITY declarations."
                                ),
                            )
                        tail = window[-_XXE_TAIL_BYTES:]
    except UploadValidationError:
        raise
    except (zipfile.BadZipFile, RuntimeError, zlib.error, OSError) as exc:
        raise UploadValidationError(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            code="CORRUPT_DOCX",
            detail=f"File '{original_filename}' is a corrupted DOCX archive.",
        ) from exc
    return "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _validate_staged_file_content(
    *,
    path: Path,
    ext: str,
    special_filename: str | None,
    original_filename: str,
    max_file_bytes: int,
) -> str:
    """Validate actual file magic bytes / structure and return authoritative MIME."""
    del max_file_bytes
    if path.stat().st_size == 0:
        raise UploadValidationError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="EMPTY_FILE",
            detail=f"Uploaded file '{original_filename}' is empty.",
        )

    if ext == ".pdf":
        with path.open("rb") as fh:
            header = fh.read(5)
        if header != b"%PDF-":
            raise UploadValidationError(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                code="INVALID_PDF_MAGIC",
                detail=f"File '{original_filename}' is not a valid PDF document.",
            )
        return "application/pdf"

    if ext == ".docx":
        return _validate_docx_archive(path=path, original_filename=original_filename)

    if ext in _TEXT_EXTENSIONS or special_filename is not None:
        raw_bytes = path.read_bytes()
        binary_reason = _has_disallowed_binary_bytes(raw_bytes)
        if binary_reason is not None:
            raise UploadValidationError(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                code="BINARY_CONTENT_IN_TEXT_FILE",
                detail=f"File '{original_filename}' contains {binary_reason} and is not valid text.",
            )
        try:
            decoded = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise UploadValidationError(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                code="INVALID_TEXT_ENCODING",
                detail=f"File '{original_filename}' must be valid UTF-8 text.",
            ) from exc
        if not decoded.strip():
            raise UploadValidationError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="EMPTY_FILE",
                detail=f"Uploaded file '{original_filename}' contains no text.",
            )
        if special_filename is not None:
            return "text/plain"
        return _TEXT_MIME_BY_EXTENSION.get(ext, "text/plain")

    raise UploadValidationError(
        status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
        code="UNSUPPORTED_FILE_TYPE",
        detail=f"Unsupported file extension '{ext}'.",
    )


async def _stage_single_upload(
    *,
    upload: UploadFile,
    root: Path,
    batch_rel: Path,
    max_file_bytes: int,
    max_total_bytes: int,
    total_bytes_so_far: int,
) -> tuple[StagedUploadFile, int]:
    """Stream and validate one uploaded file off the asyncio event loop."""
    raw_name = upload.filename or "upload"
    base_name = Path(raw_name.replace("\\", "/")).name.strip()
    ext = Path(base_name).suffix.lower()
    special_entry = (
        _ALLOWED_FILENAME_MAP.get(base_name.lower()) if ext == "" else None
    )
    if ext not in ALLOWED_EXTENSIONS and special_entry is None:
        raise UploadValidationError(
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

    hasher = hashlib.sha256()
    file_bytes = 0
    running_total = total_bytes_so_far
    out_fh = await asyncio.to_thread(target_path.open, "wb")
    try:
        try:
            while True:
                chunk = await upload.read(STREAM_CHUNK_BYTES)
                if not chunk:
                    break
                file_bytes += len(chunk)
                running_total += len(chunk)
                if file_bytes > max_file_bytes:
                    raise UploadValidationError(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        code="FILE_TOO_LARGE",
                        detail=(
                            f"File '{safe_name}' exceeds maximum size of "
                            f"{max_file_bytes} bytes."
                        ),
                    )
                if running_total > max_total_bytes:
                    raise UploadValidationError(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        code="TOTAL_UPLOAD_TOO_LARGE",
                        detail=(
                            f"Combined upload size exceeds maximum of "
                            f"{max_total_bytes} bytes."
                        ),
                    )
                hasher.update(chunk)
                await asyncio.to_thread(out_fh.write, chunk)
        finally:
            await asyncio.to_thread(out_fh.close)

        detected_mime = await asyncio.to_thread(
            _validate_staged_file_content,
            path=target_path,
            ext=ext,
            special_filename=special_entry[0] if special_entry is not None else None,
            original_filename=safe_name,
            max_file_bytes=max_file_bytes,
        )
    except Exception:
        await asyncio.to_thread(delete_staged_files, root, [storage_key])
        raise

    return (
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
        ),
        running_total,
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
        raise UploadValidationError(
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
    total_bytes = 0

    try:
        await asyncio.to_thread(batch_dir.mkdir, parents=True, exist_ok=True)
        for upload in files:
            staged_item, total_bytes = await _stage_single_upload(
                upload=upload,
                root=root,
                batch_rel=batch_rel,
                max_file_bytes=max_file_bytes,
                max_total_bytes=max_total_bytes,
                total_bytes_so_far=total_bytes,
            )
            staged.append(staged_item)
        return staged
    except Exception:
        await asyncio.to_thread(
            delete_staged_files,
            root,
            [item.storage_key for item in staged],
        )
        raise
    finally:
        for upload in files:
            try:
                await upload.close()
            except Exception:
                logger.debug("Ignoring upload close error", exc_info=True)


async def stream_and_validate_uploads_partial(
    *,
    files: list[UploadFile],
    storage_root: str | Path,
    workspace_id: uuid.UUID,
    staging_batch_id: uuid.UUID,
    max_files: int,
    max_file_bytes: int,
    max_total_bytes: int,
) -> tuple[list[StagedUploadFile], list[dict[str, str]]]:
    """Validate a mixed upload batch per file, keeping valid files and reporting rejections."""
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
    rejected: list[dict[str, str]] = []
    total_bytes = 0

    try:
        await asyncio.to_thread(batch_dir.mkdir, parents=True, exist_ok=True)
        for idx, upload in enumerate(files):
            display_name = sanitize_filename(upload.filename or "upload")
            if idx >= max_files:
                rejected.append(
                    {
                        "filename": display_name,
                        "code": "TOO_MANY_FILES",
                        "message": f"Maximum {max_files} files allowed per upload.",
                    }
                )
                continue
            try:
                staged_item, total_bytes = await _stage_single_upload(
                    upload=upload,
                    root=root,
                    batch_rel=batch_rel,
                    max_file_bytes=max_file_bytes,
                    max_total_bytes=max_total_bytes,
                    total_bytes_so_far=total_bytes,
                )
                staged.append(staged_item)
            except ApiError as exc:
                rejected.append(
                    {
                        "filename": display_name,
                        "code": exc.code,
                        "message": exc.detail,
                    }
                )
        return staged, rejected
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
