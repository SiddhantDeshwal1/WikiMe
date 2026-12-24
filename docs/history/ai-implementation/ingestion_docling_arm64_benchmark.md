# Ingestion Docling vs `pypdf` ARM64 Benchmark Status (`V1_053` Phase 0.3)

**Date:** 2026-12-24  
**Decision:** **Keep `DOCLING_ENABLED=False` (default per `D2`)** until benchmarked on the ARM64 target host (`alpha-home-01`).

## Local Host Status (Not ARM64 Target)

- **Architecture:** `x86_64` (ARM64 target: `False`)
- **OS / Python:** `Linux 7.3.8-1-cachyos` / Python `3.11.15` (`.venv`)
- **CPU / RAM:** `8` cores / `21892.4` MiB
- **`pypdf`:** `7.4.2` (installed)
- **`docling`:** `not installed`
- **Current `runner.py` isolation limit reference:** `512 MiB RLIMIT_AS` / `30s` timeout

## Measured Baseline on Local `x86_64` Host

Executed via `services/wikime-ai/scripts/benchmark_docling_arm64.py` using its built-in synthetic PDF fixtures (`digital_text.pdf`, `table_layout.pdf`, `scanned_image_only.pdf`, `mixed_partial.pdf`):

| Engine | Status | Cold Start (s) | Avg sec/page | Peak RSS (MiB) | VmPeak (MiB) |
| --- | --- | ---: | ---: | ---: | ---: |
| `pypdf` | `ok` | `0.1202` | `0.0029` | `38.99` | `56.53` |
| `docling` | `not_installed` | `n/a` | `n/a` | `n/a` | Optional package not installed |

### Per-Fixture `pypdf` Baseline

| Fixture | Pages | Extracted | Unreadable Pages | sec/page | Table Fidelity | Scanned Recovered |
| --- | ---: | ---: | --- | ---: | ---: | --- |
| `digital_text.pdf` | 2 | 2 | `[]` | `0.0092` | `n/a` | `n/a` |
| `table_layout.pdf` | 1 | 1 | `[]` | `0.0027` | `1.000` | `n/a` |
| `scanned_image_only.pdf` | 2 | 0 | `[1, 2]` | `0.0009` | `n/a` | `0/2` |
| `mixed_partial.pdf` | 4 | 2 | `[2, 4]` | `0.0008` | `n/a` | `0/2` |

## Pending ARM64 Target Verification

ARM64 (`aarch64`) measurements for `docling` cold-start latency, sec/page, peak RSS, `VmPeak`, image footprint, multi-column table fidelity, and scanned-page OCR recovery have **not** yet been collected.

Re-run on the ARM64 target environment (with optional `docling` installed in an isolated test environment or container) before revisiting `D2`:

```bash
python services/wikime-ai/scripts/benchmark_docling_arm64.py \
  --require-docling \
  --json-out /tmp/docling_arm64_report.json \
  --md-out /tmp/docling_arm64_report.md
```

Until that run passes within the approved memory/container envelope on `alpha-home-01`, keep `DOCLING_ENABLED=False` and rely on `pypdf` with honest per-page partial-extraction reporting.
