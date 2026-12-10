"""Subprocess-isolated document extraction runner with RLIMIT_AS and timeout caps."""

from __future__ import annotations

import multiprocessing as mp
import os
import resource
import sys
from collections.abc import Sequence
from multiprocessing.connection import Connection

from app.extraction.factory import ExtractorFactory
from app.extraction.protocols import (
    EXTRACTION_CHAR_LIMIT_EXCEEDED,
    EXTRACTION_FAILED,
    EXTRACTION_MEMORY_LIMIT,
    EXTRACTION_TIMEOUT,
    ExtractionError,
    ExtractionResult,
)


def _apply_memory_limit(memory_limit_bytes: int) -> None:
    if memory_limit_bytes <= 0:
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        target_soft = memory_limit_bytes
        if hard != resource.RLIM_INFINITY and hard < target_soft:
            target_soft = hard
        resource.setrlimit(resource.RLIMIT_AS, (target_soft, hard))
    except (OSError, ValueError):
        # Some containers / non-Linux environments disallow RLIMIT_AS adjustments.
        pass


def _subprocess_worker(
    conn: Connection,
    data: bytes,
    filename: str,
    declared_mime: str | None,
    max_chars: int,
    max_pdf_pages: int,
    memory_limit_bytes: int,
) -> None:
    """Entrypoint executed inside a spawned child process."""
    try:
        _apply_memory_limit(memory_limit_bytes)
        factory = ExtractorFactory()
        detected_mime = factory.detect_mime(
            data,
            filename=filename,
            declared_mime=declared_mime,
        )
        extractor = factory.create(detected_mime)
        result = extractor.extract(
            data,
            filename=filename,
            detected_mime=detected_mime,
            max_chars=max_chars,
            max_pdf_pages=max_pdf_pages,
        )
        conn.send(("ok", result.model_dump()))
    except ExtractionError as exc:
        conn.send(
            (
                "extraction_error",
                {
                    "code": exc.code,
                    "message": exc.message,
                    "retryable": exc.retryable,
                    "details": exc.details,
                },
            )
        )
    except MemoryError:
        conn.send(
            (
                "extraction_error",
                {
                    "code": EXTRACTION_MEMORY_LIMIT,
                    "message": "Document extraction exceeded memory limit.",
                    "retryable": False,
                    "details": {},
                },
            )
        )
    except Exception as exc:
        conn.send(
            (
                "extraction_error",
                {
                    "code": EXTRACTION_FAILED,
                    "message": f"Unexpected extraction failure: {type(exc).__name__}",
                    "retryable": False,
                    "details": {},
                },
            )
        )
    finally:
        conn.close()


class SubprocessExtractionRunner:
    """Executes document extraction in an isolated spawned subprocess with RLIMIT_AS & timeout."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
        memory_limit_bytes: int = 512 * 1024 * 1024,
        use_subprocess: bool = True,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be > 0")
        self._timeout_seconds = timeout_seconds
        self._memory_limit_bytes = memory_limit_bytes
        self._use_subprocess = use_subprocess

    def extract_bytes(
        self,
        data: bytes,
        *,
        filename: str = "",
        declared_mime: str | None = None,
        max_chars: int = 200_000,
        max_pdf_pages: int = 100,
    ) -> ExtractionResult:
        """Verify MIME via magic bytes and extract document text in an isolated child process."""
        if not self._use_subprocess:
            factory = ExtractorFactory()
            detected_mime = factory.detect_mime(
                data,
                filename=filename,
                declared_mime=declared_mime,
            )
            extractor = factory.create(detected_mime)
            return extractor.extract(
                data,
                filename=filename,
                detected_mime=detected_mime,
                max_chars=max_chars,
                max_pdf_pages=max_pdf_pages,
            )

        ctx = mp.get_context("spawn")
        recv_conn, send_conn = ctx.Pipe(duplex=False)
        proc = ctx.Process(
            target=_subprocess_worker,
            args=(
                send_conn,
                data,
                filename,
                declared_mime,
                max_chars,
                max_pdf_pages,
                self._memory_limit_bytes,
            ),
            daemon=True,
        )

        # Ensure spawned child can import `app.*` even if invoked from outside service root
        service_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        existing_pp = os.environ.get("PYTHONPATH", "")
        added_pp = False
        if service_root not in sys.path:
            sys.path.insert(0, service_root)
        if service_root not in existing_pp.split(os.pathsep):
            os.environ["PYTHONPATH"] = (
                f"{service_root}{os.pathsep}{existing_pp}" if existing_pp else service_root
            )
            added_pp = True

        try:
            proc.start()
        finally:
            if added_pp:
                if existing_pp:
                    os.environ["PYTHONPATH"] = existing_pp
                else:
                    os.environ.pop("PYTHONPATH", None)
            send_conn.close()

        try:
            # Drain pipe BEFORE proc.join() to prevent pipe buffer deadlock on large outputs.
            if not recv_conn.poll(self._timeout_seconds):
                if proc.is_alive():
                    proc.terminate()
                    proc.join(timeout=1.0)
                if proc.is_alive():
                    proc.kill()
                    proc.join(timeout=1.0)
                raise ExtractionError(
                    EXTRACTION_TIMEOUT,
                    f"Document extraction timed out after {self._timeout_seconds:.1f}s.",
                    details={"timeout_seconds": self._timeout_seconds},
                )

            try:
                status, payload = recv_conn.recv()
            except EOFError as exc:
                proc.join(timeout=1.0)
                exitcode = proc.exitcode
                if exitcode is not None and exitcode < 0:
                    raise ExtractionError(
                        EXTRACTION_MEMORY_LIMIT,
                        f"Extraction subprocess terminated by signal {-exitcode} (memory/resource limit).",
                    ) from exc
                raise ExtractionError(
                    EXTRACTION_FAILED,
                    f"Extraction subprocess exited unexpectedly (exitcode={exitcode}).",
                ) from exc

            proc.join(timeout=2.0)
            if status == "ok":
                return ExtractionResult.model_validate(payload)

            if status == "extraction_error" and isinstance(payload, dict):
                raise ExtractionError(
                    payload.get("code", EXTRACTION_FAILED),
                    payload.get("message", "Document extraction failed."),
                    retryable=bool(payload.get("retryable", False)),
                    details=payload.get("details") or {},
                )

            raise ExtractionError(EXTRACTION_FAILED, "Unknown extraction subprocess response.")
        finally:
            recv_conn.close()
            if proc.is_alive():
                proc.terminate()
                proc.join(timeout=1.0)


def enforce_submission_char_limit(
    results: Sequence[ExtractionResult],
    *,
    max_total_chars: int = 200_000,
) -> int:
    """Verify combined extracted characters across a submission stay <= max_total_chars."""
    total = sum(r.char_count for r in results)
    if total > max_total_chars:
        raise ExtractionError(
            EXTRACTION_CHAR_LIMIT_EXCEEDED,
            f"Combined extracted text across submission exceeds {max_total_chars} characters ({total}).",
            details={"total_chars": total, "max_chars": max_total_chars},
        )
    return total
