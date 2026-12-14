# `[V1_044]` Phase 3 Execution Evidence — Lossless Parsing, Chunking, and Context

**Task ID:** `V1_044`  
**Phase:** Phase 3 (`P03.S1.T1` – `P03.S2.GATE`)  
**Branch:** `main` (local commits per phase; push deferred until all phases complete)  
**Feature Default:** `KNOWLEDGE_ACCURACY_V2_ENABLED=False` preserved

---

## Stage 3.1 — Preserve Source and Build Structure (`P03.S1.T1` – `P03.S1.GATE`)

### `P03.S1.T1` — Lossless Tokenizer & Exact Original-Source Slicing in `chunker.py`
- Updated [`services/wikime-ai/app/chunking/chunker.py`](../../../services/wikime-ai/app/chunking/chunker.py):
  - Removed lossy `_OFFLINE_TOKEN_RE` (and obsolete `_CL100K_URL` / `_is_tiktoken_cached_locally` helpers).
  - Updated `OfflineRegexTokenizer` to delegate lossless splitting to `LosslessCodePointSplitter` from `app.chunking.tokenizer`.
  - Updated `OfflineTiktokenOrFallback` to delegate offline counting/splitting to `PinnedLosslessTokenizer`.
  - Replaced stripping/joining in `_split_block_into_units` and `_join_units` with exact `[start, end)` original-source slicing (`_sentence_spans` + contiguous span merging) while preserving whitespace-only input guards without mutating source text.
- Removed `@pytest.mark.xfail` from `test_repro_unicode_reconstruction_loss` in [`services/wikime-ai/tests/test_baseline_defect_reproductions.py`](../../../services/wikime-ai/tests/test_baseline_defect_reproductions.py); verified it now **PASSES** (while the 3 remaining Phase 4/6/10 defect reproductions still **XFAIL**).

### `P03.S1.T2` & `P03.S1.T3` — Structural Markdown/Text Parser & Per-Location Ancestry
- Created [`services/wikime-ai/app/extraction/lossless_parser.py`](../../../services/wikime-ai/app/extraction/lossless_parser.py) (exported via [`services/wikime-ai/app/extraction/__init__.py`](../../../services/wikime-ai/app/extraction/__init__.py)):
  - `LosslessBlockType` (`heading`, `paragraph`, `list`, `code`, `table`, `plain`), `LosslessBlock` (`.to_source_block_span()` -> `wikime_db.contracts.SourceBlockSpan`), `LosslessParsedDocument` (`source_sha256`, `.to_source_block_spans()`), and `parse_lossless_blocks(...)`.
  - Tracks exact Unicode code-point `[start, end)` slices via `splitlines(keepends=True)` without normalizing CRLF/LF or stripping block content (`source_text[b.start:b.end] == b.text` validated across all blocks).
  - Recognizes ATX headings, setext headings, fenced code blocks (`language` metadata), pipe tables (`header_lines`/`delimiter_line`/`columns` metadata), unordered/ordered/nested lists, blockquotes/thematic breaks, paragraphs, and `.txt` plain text; empty/whitespace-only text returns `blocks=()`.
  - Uses an explicit heading stack for `heading_path` and location-based `block_id` (`blk_{block_index:04d}_s{start}_e{end}`) / `parent_block_id` links so duplicate headings/paragraphs keep distinct exact spans and ancestry.
- Added [`services/wikime-ai/tests/test_lossless_parser.py`](../../../services/wikime-ai/tests/test_lossless_parser.py) (`11 passed`).

### `P03.S1.GATE` Verification
- Ran `/tmp/wikime-ai-v1044/bin/pytest services/wikime-ai/tests/test_lossless_parser.py services/wikime-ai/tests/test_chunking.py services/wikime-ai/tests/test_extraction.py services/wikime-ai/tests/test_baseline_defect_reproductions.py -v`: **`24 passed, 3 xfailed in 5.72s`**.

---

## Stage 3.2 — Chunk and Contextualize (`P03.S2.T1` – `P03.S2.GATE`)

### `P03.S2.T1` & `P03.S2.T2` — Bounded V2 Chunker, Section-Scoped Overlap & Structural Metadata
- Created [`services/wikime-ai/app/chunking/v2_chunker.py`](../../../services/wikime-ai/app/chunking/v2_chunker.py) (exported via [`services/wikime-ai/app/chunking/__init__.py`](../../../services/wikime-ai/app/chunking/__init__.py)):
  - `ChunkSourceSpan`, `V2Chunk`, `V2ChunkingResult`, `V2BoundedChunker` (`target_tokens=400`, `hard_max_tokens=600`, `overlap_tokens=50`, plus `.from_settings(settings)`).
  - Keeps documents fitting `<= 600` tokens whole (`is_whole_note=True`); packs larger documents toward `400` without ever exceeding `600` (including exact separator tokens from `document.source_text`).
  - Losslessly splits oversized prose, list, table, and fenced code blocks across sentence/list/line/word/`PinnedLosslessTokenizer` boundaries with zero character loss.
  - Applies `<= 50`-token trailing overlap strictly within matching `tuple(heading_path)` sections, tags spans with `is_overlap=True/False` for deterministic deduplication, and preserves `table_headers` / `code_languages` separately inside `structural_metadata` without mutating `exact_text`.
- Added [`services/wikime-ai/tests/test_v2_chunking.py`](../../../services/wikime-ai/tests/test_v2_chunking.py) (`9 passed`).

### `P03.S2.T3` & `P03.S2.T4` — Contextualizer & Manifest-Keyed Chunk Artifacts
- Created [`services/wikime-ai/app/chunking/contextualizer.py`](../../../services/wikime-ai/app/chunking/contextualizer.py) (exported via [`services/wikime-ai/app/chunking/__init__.py`](../../../services/wikime-ai/app/chunking/__init__.py)):
  - Installed `CHUNK_CONTEXTUALIZER_PROMPT_VERSION = "chunk_contextualizer_v1"` and `CHUNK_CONTEXTUALIZER_SYSTEM_PROMPT` with `<untrusted_evidence>` delimiter escaping (`wrap_untrusted_evidence`), plus strict `ChunkContextualizerOutput` (`retrieval_prefix`, `evidence_refs[]`).
  - Implemented deterministic `build_deterministic_prefix(...)`, `make_manifest_chunk_id(...)` (UUIDv5 over `ProcessingManifest.manifest_fingerprint` + `chunk_index` + canonical spans), `ManifestChunkArtifact` (separate `exact_text`, `deterministic_prefix`, `contextual_prefix`, `retrieval_text`, `exact_token_count`, `retrieval_token_count`, `source_spans`, `parent_block_id`, `heading_path`), and `ChunkContextualizer.contextualize_chunks(...)`.
  - When `enable_llm_contextualization=True`, validates every model `ModelEvidenceRef` via `wikime_db.contracts.resolve_evidence_span(...)` and bounded `max_prefix_tokens`; rejects invented/ambiguous/mismatched referents or provider errors cleanly by falling back to `deterministic_prefix` (`llm_rejected_fallback` / `llm_error_fallback`) with `exact_text` intact.
- Added [`services/wikime-ai/tests/test_contextualizer.py`](../../../services/wikime-ai/tests/test_contextualizer.py) (`14 passed`, including end-to-end `V2BoundedChunker` integration).

### `P03.S2.GATE` Full Verification
- `ruff check` on `services/wikime-db` and all new/updated Phase 3 `wikime-ai` modules/tests: **`All checks passed!`**
- `services/wikime-ai/tests`: **`213 passed, 3 xfailed in 22.18s`**
- `services/wikime-db/tests` (disposable PostgreSQL 18 `wikime-p3-pg`): **`107 passed in 30.05s`**
- `services/wikime-backend/tests` (disposable PostgreSQL 18 `wikime-p3-pg`): **`111 passed in 30.38s`** (temporary container `wikime-p3-pg` removed)
- Root governance: `diff -u AGENTS.md GEMINI.md`, `validate-oci-secrets-map.py`, and `git diff --check` clean.
