#!/usr/bin/env python3
"""Standalone benchmark comparing pypdf vs optional docling for ARM64 adoption (V1_053 Phase 0.3).

Measures cold-start import/init time, seconds/page, peak RSS, VmPeak, table fidelity,
and scanned-page recovery in isolated child subprocesses. Handles missing ``docling``
gracefully so it can run safely on developer machines before ARM64 target testing.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import resource
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# Default provisional adoption criteria aligned with runner.py (512 MiB RLIMIT_AS / 30s).
DEFAULT_MAX_PEAK_RSS_MIB = 1536.0
DEFAULT_MAX_SEC_PER_PAGE = 5.0
DEFAULT_MAX_COLD_START_SECONDS = 30.0
RUNNER_RLIMIT_AS_MIB = 512.0


def _read_proc_status_kib(field: str) -> int | None:
    status_path = Path("/proc/self/status")
    if not status_path.exists():
        return None
    try:
        for line in status_path.read_text(encoding="utf-8").splitlines():
            if line.startswith(f"{field}:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1])
    except OSError:
        return None
    return None


def _read_total_ram_mib() -> float | None:
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return None
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return round(int(parts[1]) / 1024.0, 1)
    except OSError:
        return None
    return None


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_minimal_pdf(pages_spec: list[dict[str, Any]]) -> bytes:
    """Build a valid minimal PDF 1.4 document using only stdlib bytes.

    Each item in ``pages_spec`` is either:
    - ``{"kind": "text", "lines": ["..."]}``
    - ``{"kind": "table", "rows": [["h1", "h2"], ...]}``
    - ``{"kind": "image"}`` (1x1 grayscale raster XObject, zero text operators)
    """
    objects: list[bytes] = []

    def add_obj(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    catalog_id = add_obj(b"")  # placeholder 1
    pages_id = add_obj(b"")  # placeholder 2
    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    img_id = add_obj(
        b"<< /Type /XObject /Subtype /Image /Width 2 /Height 2 "
        b"/ColorSpace /DeviceGray /BitsPerComponent 8 /Length 4 >>\n"
        b"stream\n\x80\xff\x80\xff\nendstream"
    )

    page_ids: list[int] = []
    for spec in pages_spec:
        kind = spec["kind"]
        if kind == "text":
            ops = ["BT", "/F1 11 Tf", "50 750 Td", "15 TL"]
            for i, line in enumerate(spec["lines"]):
                escaped = _pdf_escape(line)
                ops.append(f"({escaped}) Tj" if i == 0 else f"T* ({escaped}) Tj")
            ops.append("ET")
            stream = "\n".join(ops).encode("latin-1")
            content_id = add_obj(
                f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
                + stream
                + b"\nendstream"
            )
            page_id = add_obj(
                (
                    f"<< /Type /Page /Parent {pages_id} 0 R "
                    f"/MediaBox [0 0 612 792] "
                    f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
                    f"/Contents {content_id} 0 R >>"
                ).encode("ascii")
            )
        elif kind == "table":
            rows: list[list[str]] = spec["rows"]
            col_w = 150
            row_h = 22
            x0, y0 = 50, 740
            ops = ["0.5 w"]
            num_cols = max(len(r) for r in rows)
            num_rows = len(rows)
            for r_idx in range(num_rows + 1):
                y = y0 - r_idx * row_h
                ops.append(f"{x0} {y} m {x0 + num_cols * col_w} {y} l S")
            for c_idx in range(num_cols + 1):
                x = x0 + c_idx * col_w
                ops.append(f"{x} {y0} m {x} {y0 - num_rows * row_h} l S")
            ops.append("BT /F1 10 Tf")
            for r_idx, row in enumerate(rows):
                y = y0 - r_idx * row_h - 15
                for c_idx, cell in enumerate(row):
                    x = x0 + c_idx * col_w + 6
                    ops.append(f"1 0 0 1 {x} {y} Tm ({_pdf_escape(cell)}) Tj")
            ops.append("ET")
            stream = "\n".join(ops).encode("latin-1")
            content_id = add_obj(
                f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
                + stream
                + b"\nendstream"
            )
            page_id = add_obj(
                (
                    f"<< /Type /Page /Parent {pages_id} 0 R "
                    f"/MediaBox [0 0 612 792] "
                    f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
                    f"/Contents {content_id} 0 R >>"
                ).encode("ascii")
            )
        elif kind == "image":
            stream = b"q 400 0 0 400 100 200 cm /Im1 Do Q"
            content_id = add_obj(
                f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
                + stream
                + b"\nendstream"
            )
            page_id = add_obj(
                (
                    f"<< /Type /Page /Parent {pages_id} 0 R "
                    f"/MediaBox [0 0 612 792] "
                    f"/Resources << /XObject << /Im1 {img_id} 0 R >> >> "
                    f"/Contents {content_id} 0 R >>"
                ).encode("ascii")
            )
        else:
            raise ValueError(f"Unsupported page kind: {kind}")
        page_ids.append(page_id)

    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[catalog_id - 1] = f"<< /Type /Catalog /Pages {pages_id} 0 R >>".encode("ascii")
    objects[pages_id - 1] = (
        f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>".encode("ascii")
    )

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return bytes(out)


def _generate_synthetic_fixtures(target_dir: Path) -> list[dict[str, Any]]:
    fixtures_spec = [
        {
            "name": "digital_text.pdf",
            "pages": 2,
            "scanned_pages": [],
            "expected_table_rows": [],
            "bytes": _build_minimal_pdf(
                [
                    {
                        "kind": "text",
                        "lines": [
                            "WikiMe Synthetic Benchmark - Digital Page 1",
                            "Purpose: Measure baseline pypdf vs docling latency and memory.",
                            "Owner: Platform Engineering",
                        ],
                    },
                    {
                        "kind": "text",
                        "lines": [
                            "WikiMe Synthetic Benchmark - Digital Page 2",
                            "TLS certificates rotate automatically 30 days before expiry.",
                            "Backup restore drill scheduled for Q3 2026.",
                        ],
                    },
                ]
            ),
        },
        {
            "name": "table_layout.pdf",
            "pages": 1,
            "scanned_pages": [],
            "expected_table_rows": [
                ["Region", "CPU", "Memory"],
                ["us-east", "16", "64 GiB"],
                ["ap-south", "8", "32 GiB"],
            ],
            "bytes": _build_minimal_pdf(
                [
                    {
                        "kind": "table",
                        "rows": [
                            ["Region", "CPU", "Memory"],
                            ["us-east", "16", "64 GiB"],
                            ["ap-south", "8", "32 GiB"],
                        ],
                    }
                ]
            ),
        },
        {
            "name": "scanned_image_only.pdf",
            "pages": 2,
            "scanned_pages": [1, 2],
            "expected_table_rows": [],
            "bytes": _build_minimal_pdf([{"kind": "image"}, {"kind": "image"}]),
        },
        {
            "name": "mixed_partial.pdf",
            "pages": 4,
            "scanned_pages": [2, 4],
            "expected_table_rows": [],
            "bytes": _build_minimal_pdf(
                [
                    {
                        "kind": "text",
                        "lines": [
                            "Page 1: Project Charter",
                            "Scope: Internal knowledge base indexing.",
                        ],
                    },
                    {"kind": "image"},
                    {
                        "kind": "text",
                        "lines": [
                            "Page 3: Budget Approval",
                            "Approved monthly ceiling: $600.",
                        ],
                    },
                    {"kind": "image"},
                ]
            ),
        },
    ]

    manifest: list[dict[str, Any]] = []
    for item in fixtures_spec:
        pdf_path = target_dir / item["name"]
        pdf_path.write_bytes(item["bytes"])
        manifest.append(
            {
                "name": item["name"],
                "path": str(pdf_path),
                "pages": item["pages"],
                "scanned_pages": item["scanned_pages"],
                "expected_table_rows": item["expected_table_rows"],
            }
        )
    return manifest


def _compute_table_fidelity(text: str, expected_rows: list[list[str]]) -> float | None:
    if not expected_rows:
        return None
    cells = [cell for row in expected_rows for cell in row]
    if not cells:
        return None
    matched_cells = sum(1 for cell in cells if cell in text)
    cell_score = matched_cells / len(cells)
    lines = text.splitlines()
    row_cooccur = 0
    for row in expected_rows:
        if any(all(cell in line for cell in row) for line in lines):
            row_cooccur += 1
    row_score = row_cooccur / len(expected_rows)
    return round(0.5 * cell_score + 0.5 * row_score, 3)


def _worker_run_engine(engine: str, fixtures_json: str) -> dict[str, Any]:
    """Executed inside an isolated subprocess to measure clean cold start and memory."""
    fixtures: list[dict[str, Any]] = json.loads(fixtures_json)
    t_import_start = time.perf_counter()

    if engine == "pypdf":
        from pypdf import PdfReader

        cold_start_s = time.perf_counter() - t_import_start
        results: list[dict[str, Any]] = []
        for fx in fixtures:
            t0 = time.perf_counter()
            reader = PdfReader(fx["path"], strict=False)
            page_texts: list[str] = []
            unreadable_pages: list[int] = []
            for idx, page in enumerate(reader.pages, start=1):
                txt = (page.extract_text() or "").strip()
                if txt:
                    page_texts.append(txt)
                else:
                    unreadable_pages.append(idx)
            elapsed_s = time.perf_counter() - t0
            combined = "\n".join(page_texts)
            total_pages = len(reader.pages)
            scanned = set(fx.get("scanned_pages") or [])
            recovered_scanned = len(scanned - set(unreadable_pages)) if scanned else None
            results.append(
                {
                    "name": fx["name"],
                    "pages": total_pages,
                    "extracted_pages": len(page_texts),
                    "unreadable_pages": unreadable_pages,
                    "elapsed_seconds": round(elapsed_s, 4),
                    "sec_per_page": round(elapsed_s / max(1, total_pages), 4),
                    "table_fidelity_score": _compute_table_fidelity(
                        combined, fx.get("expected_table_rows") or []
                    ),
                    "scanned_pages_total": len(scanned),
                    "scanned_pages_recovered": recovered_scanned,
                    "char_count": len(combined),
                    "error": None,
                }
            )
    elif engine == "docling":
        from docling.document_converter import DocumentConverter

        converter = DocumentConverter()
        cold_start_s = time.perf_counter() - t_import_start
        results = []
        for fx in fixtures:
            t0 = time.perf_counter()
            try:
                conv = converter.convert(fx["path"])
                combined = conv.document.export_to_markdown() or ""
                elapsed_s = time.perf_counter() - t0
                total_pages = int(fx.get("pages") or 1)
                scanned = set(fx.get("scanned_pages") or [])
                has_chars = len(combined.strip()) > 0
                recovered_scanned = (
                    len(scanned) if (scanned and has_chars and total_pages == len(scanned)) else None
                )
                results.append(
                    {
                        "name": fx["name"],
                        "pages": total_pages,
                        "extracted_pages": total_pages if has_chars else 0,
                        "unreadable_pages": [] if has_chars else list(range(1, total_pages + 1)),
                        "elapsed_seconds": round(elapsed_s, 4),
                        "sec_per_page": round(elapsed_s / max(1, total_pages), 4),
                        "table_fidelity_score": _compute_table_fidelity(
                            combined, fx.get("expected_table_rows") or []
                        ),
                        "scanned_pages_total": len(scanned),
                        "scanned_pages_recovered": recovered_scanned,
                        "char_count": len(combined),
                        "error": None,
                    }
                )
            except (OSError, RuntimeError, ValueError, TypeError) as exc:
                results.append(
                    {
                        "name": fx["name"],
                        "pages": int(fx.get("pages") or 0),
                        "extracted_pages": 0,
                        "unreadable_pages": [],
                        "elapsed_seconds": round(time.perf_counter() - t0, 4),
                        "sec_per_page": None,
                        "table_fidelity_score": None,
                        "scanned_pages_total": len(fx.get("scanned_pages") or []),
                        "scanned_pages_recovered": 0,
                        "char_count": 0,
                        "error": f"{type(exc).__name__}: {exc}",
                    }
                )
    else:
        raise ValueError(f"Unknown engine: {engine}")

    ru_maxrss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    peak_rss_kib = int(ru_maxrss) if sys.platform.startswith("linux") else int(ru_maxrss // 1024)
    vm_peak_kib = _read_proc_status_kib("VmPeak")
    vm_hwm_kib = _read_proc_status_kib("VmHWM")

    total_pages_all = sum(r["pages"] for r in results)
    total_elapsed = sum(r["elapsed_seconds"] for r in results)
    return {
        "engine": engine,
        "status": "ok",
        "cold_start_seconds": round(cold_start_s, 4),
        "total_pages": total_pages_all,
        "total_elapsed_seconds": round(total_elapsed, 4),
        "avg_sec_per_page": round(total_elapsed / max(1, total_pages_all), 4),
        "peak_rss_kib": peak_rss_kib,
        "peak_rss_mib": round(peak_rss_kib / 1024.0, 2),
        "vm_peak_kib": vm_peak_kib,
        "vm_peak_mib": round(vm_peak_kib / 1024.0, 2) if vm_peak_kib is not None else None,
        "vm_hwm_kib": vm_hwm_kib,
        "fixtures": results,
    }


def _run_engine_in_subprocess(engine: str, fixtures: list[dict[str, Any]]) -> dict[str, Any]:
    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--internal-worker",
        engine,
        "--internal-fixtures",
        json.dumps(fixtures),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=300)
    if proc.returncode != 0:
        return {
            "engine": engine,
            "status": "error",
            "error": (proc.stderr or proc.stdout or f"exit code {proc.returncode}").strip(),
            "fixtures": [],
        }
    return json.loads(proc.stdout)


def _package_version(pkg: str) -> str | None:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version(pkg)
    except PackageNotFoundError:
        return None


def _evaluate_docling_adoption(
    arch: str,
    docling_result: dict[str, Any],
    *,
    max_peak_rss_mib: float,
    max_sec_per_page: float,
    max_cold_start_seconds: float,
) -> dict[str, Any]:
    is_arm64 = arch.lower() in {"aarch64", "arm64"}
    if docling_result["status"] != "ok":
        return {
            "target_is_arm64": is_arm64,
            "decision": "KEEP_DOCLING_ENABLED_FALSE",
            "passed": False,
            "reasons": [
                f"docling status={docling_result['status']}: {docling_result.get('reason') or docling_result.get('error')}"
            ],
        }
    reasons: list[str] = []
    if not is_arm64:
        reasons.append(f"Host architecture is {arch}, not ARM64 (aarch64/arm64).")
    if docling_result["peak_rss_mib"] > max_peak_rss_mib:
        reasons.append(
            f"peak_rss_mib={docling_result['peak_rss_mib']} exceeds threshold {max_peak_rss_mib}."
        )
    if docling_result["avg_sec_per_page"] > max_sec_per_page:
        reasons.append(
            f"avg_sec_per_page={docling_result['avg_sec_per_page']} exceeds threshold {max_sec_per_page}."
        )
    if docling_result["cold_start_seconds"] > max_cold_start_seconds:
        reasons.append(
            f"cold_start_seconds={docling_result['cold_start_seconds']} exceeds threshold {max_cold_start_seconds}."
        )
    passed = len(reasons) == 0
    return {
        "target_is_arm64": is_arm64,
        "decision": "ELIGIBLE_FOR_DOCLING_CANARY" if passed else "KEEP_DOCLING_ENABLED_FALSE",
        "passed": passed,
        "reasons": reasons or ["All provisional ARM64 criteria met."],
    }


def _render_markdown(report: dict[str, Any]) -> str:
    env = report["environment"]
    decision = report["adoption_decision"]
    lines = [
        "# Docling vs `pypdf` Benchmark Summary",
        "",
        f"- **Timestamp (UTC):** {report['timestamp_utc']}",
        f"- **Architecture:** `{env['machine']}` (ARM64 target: `{decision['target_is_arm64']}`)",
        f"- **OS / Python:** `{env['system']} {env['release']}` / Python `{env['python_version']}`",
        f"- **CPU / RAM:** `{env['cpu_count']}` cores / `{env['total_ram_mib']}` MiB",
        f"- **`pypdf`:** `{env['pypdf_version'] or 'not installed'}`",
        f"- **`docling`:** `{env['docling_version'] or 'not installed'}`",
        f"- **Current `runner.py` limit reference:** `{RUNNER_RLIMIT_AS_MIB:.0f} MiB RLIMIT_AS`",
        f"- **Decision:** **`{decision['decision']}`** ({'; '.join(decision['reasons'])})",
        "",
        "## Engine Summary",
        "",
        "| Engine | Status | Cold Start (s) | Avg sec/page | Peak RSS (MiB) | VmPeak (MiB) |",
        "| --- | --- | ---: | ---: | ---: | ---: |",
    ]
    for eng in report["engines"].values():
        if eng["status"] == "ok":
            vm_peak = f"{eng['vm_peak_mib']:.2f}" if eng.get("vm_peak_mib") is not None else "n/a"
            lines.append(
                f"| `{eng['engine']}` | `{eng['status']}` | {eng['cold_start_seconds']:.4f} | "
                f"{eng['avg_sec_per_page']:.4f} | {eng['peak_rss_mib']:.2f} | {vm_peak} |"
            )
        else:
            note = eng.get("reason") or eng.get("error") or "unavailable"
            lines.append(f"| `{eng['engine']}` | `{eng['status']}` | n/a | n/a | n/a | {note} |")

    pypdf_eng = report["engines"].get("pypdf", {})
    if pypdf_eng.get("fixtures"):
        lines.extend(
            [
                "",
                "## Per-Fixture Results (`pypdf`)",
                "",
                "| Fixture | Pages | Extracted | Unreadable Pages | sec/page | Table Fidelity | Scanned Recovered |",
                "| --- | ---: | ---: | --- | ---: | ---: | --- |",
            ]
        )
        for fx in pypdf_eng["fixtures"]:
            tf = f"{fx['table_fidelity_score']:.3f}" if fx["table_fidelity_score"] is not None else "n/a"
            sr = (
                f"{fx['scanned_pages_recovered']}/{fx['scanned_pages_total']}"
                if fx["scanned_pages_total"]
                else "n/a"
            )
            lines.append(
                f"| `{fx['name']}` | {fx['pages']} | {fx['extracted_pages']} | "
                f"`{fx['unreadable_pages']}` | {fx['sec_per_page']:.4f} | {tf} | {sr} |"
            )

    docling_eng = report["engines"].get("docling", {})
    if docling_eng.get("fixtures"):
        lines.extend(
            [
                "",
                "## Per-Fixture Results (`docling`)",
                "",
                "| Fixture | Pages | Extracted | Unreadable Pages | sec/page | Table Fidelity | Scanned Recovered | Error |",
                "| --- | ---: | ---: | --- | ---: | ---: | --- | --- |",
            ]
        )
        for fx in docling_eng["fixtures"]:
            tf = f"{fx['table_fidelity_score']:.3f}" if fx["table_fidelity_score"] is not None else "n/a"
            sr = (
                f"{fx['scanned_pages_recovered']}/{fx['scanned_pages_total']}"
                if fx["scanned_pages_total"]
                else "n/a"
            )
            sp = f"{fx['sec_per_page']:.4f}" if fx["sec_per_page"] is not None else "n/a"
            lines.append(
                f"| `{fx['name']}` | {fx['pages']} | {fx['extracted_pages']} | "
                f"`{fx['unreadable_pages']}` | {sp} | {tf} | {sr} | `{fx['error'] or ''}` |"
            )

    return "\n".join(lines) + "\n"


def _load_external_pdfs(pdf_dir: Path) -> list[dict[str, Any]]:
    from pypdf import PdfReader

    fixtures: list[dict[str, Any]] = []
    for path in sorted(pdf_dir.glob("*.pdf")):
        pages = len(PdfReader(str(path), strict=False).pages)
        fixtures.append(
            {
                "name": path.name,
                "path": str(path),
                "pages": pages,
                "scanned_pages": [],
                "expected_table_rows": [],
            }
        )
    if not fixtures:
        raise SystemExit(f"No .pdf files found in {pdf_dir}")
    return fixtures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Benchmark pypdf vs optional docling for ARM64 adoption."
    )
    parser.add_argument(
        "--pdf-dir",
        type=Path,
        default=None,
        help="Optional directory of PDF files. Defaults to built-in synthetic fixtures.",
    )
    parser.add_argument("--json-out", type=Path, default=None, help="Write JSON report here.")
    parser.add_argument("--md-out", type=Path, default=None, help="Write Markdown summary here.")
    parser.add_argument(
        "--require-docling",
        action="store_true",
        help="Exit non-zero if docling is not installed.",
    )
    parser.add_argument("--max-peak-rss-mib", type=float, default=DEFAULT_MAX_PEAK_RSS_MIB)
    parser.add_argument("--max-sec-per-page", type=float, default=DEFAULT_MAX_SEC_PER_PAGE)
    parser.add_argument(
        "--max-cold-start-seconds", type=float, default=DEFAULT_MAX_COLD_START_SECONDS
    )
    parser.add_argument("--internal-worker", choices=["pypdf", "docling"], default=None)
    parser.add_argument("--internal-fixtures", type=str, default=None)
    args = parser.parse_args(argv)

    if args.internal_worker:
        payload = _worker_run_engine(args.internal_worker, args.internal_fixtures or "[]")
        print(json.dumps(payload))
        return 0

    pypdf_installed = importlib.util.find_spec("pypdf") is not None
    docling_installed = importlib.util.find_spec("docling") is not None
    machine = platform.machine()

    with tempfile.TemporaryDirectory(prefix="wikime_docling_bench_") as tmpdir:
        fixtures = (
            _load_external_pdfs(args.pdf_dir)
            if args.pdf_dir is not None
            else _generate_synthetic_fixtures(Path(tmpdir))
        )

        engines: dict[str, Any] = {}
        if pypdf_installed:
            engines["pypdf"] = _run_engine_in_subprocess("pypdf", fixtures)
        else:
            engines["pypdf"] = {
                "engine": "pypdf",
                "status": "not_installed",
                "reason": "Python package 'pypdf' is not installed in this environment.",
                "fixtures": [],
            }

        if docling_installed:
            engines["docling"] = _run_engine_in_subprocess("docling", fixtures)
        else:
            engines["docling"] = {
                "engine": "docling",
                "status": "not_installed",
                "reason": "Optional package 'docling' is not installed; keep DOCLING_ENABLED=False.",
                "fixtures": [],
            }

    decision = _evaluate_docling_adoption(
        machine,
        engines["docling"],
        max_peak_rss_mib=args.max_peak_rss_mib,
        max_sec_per_page=args.max_sec_per_page,
        max_cold_start_seconds=args.max_cold_start_seconds,
    )

    report = {
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "environment": {
            "machine": machine,
            "system": platform.system(),
            "release": platform.release(),
            "python_version": platform.python_version(),
            "cpu_count": os.cpu_count(),
            "total_ram_mib": _read_total_ram_mib(),
            "pypdf_version": _package_version("pypdf"),
            "docling_version": _package_version("docling"),
            "runner_rlimit_as_mib": RUNNER_RLIMIT_AS_MIB,
        },
        "thresholds": {
            "max_peak_rss_mib": args.max_peak_rss_mib,
            "max_sec_per_page": args.max_sec_per_page,
            "max_cold_start_seconds": args.max_cold_start_seconds,
        },
        "engines": engines,
        "adoption_decision": decision,
    }

    md = _render_markdown(report)
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.md_out is not None:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(md, encoding="utf-8")

    print(md)

    if args.require_docling and not docling_installed:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
