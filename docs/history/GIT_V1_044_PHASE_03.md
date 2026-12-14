# GIT Summary: `[V1_044]` Phase 3 — Lossless Parsing, Bounded Chunking & Verified Contextual Prefixes

- **Task ID & Title:** `[V1_044]` Sequential Implementation of WikiMe's Text Knowledge Layer (`Phase 3`)
- **Branch:** `main` (local phased commit; not pushed to `origin/main`)
- **Changes Summary:**
  - **Stage 3.1 (`P03.S1.T1`–`P03.S1.GATE`):**
    - Replaced lossy `_OFFLINE_TOKEN_RE` / `.strip()` splitting in `services/wikime-ai/app/chunking/chunker.py` with `LosslessCodePointSplitter` / `PinnedLosslessTokenizer` and exact `[start, end)` original-source slicing; removed `@pytest.mark.xfail` from `test_repro_unicode_reconstruction_loss` in `services/wikime-ai/tests/test_baseline_defect_reproductions.py`.
    - Added `services/wikime-ai/app/extraction/lossless_parser.py` (`parse_lossless_blocks`, `LosslessBlock`, `LosslessParsedDocument`, exported from `app/extraction/__init__.py`) preserving exact raw Unicode offsets (`source_text[start:end] == block.text`) for `heading`, `paragraph`, `list`, `code`, `table`, and `plain`, with explicit stack-based `heading_path` and per-location `block_id`/`parent_block_id`.
    - Added `services/wikime-ai/tests/test_lossless_parser.py`.
  - **Stage 3.2 (`P03.S2.T1`–`P03.S2.GATE`):**
    - Added `services/wikime-ai/app/chunking/v2_chunker.py` (`V2BoundedChunker`, `V2Chunk`, `V2ChunkingResult`, `ChunkSourceSpan`) keeping `<= 600`-token notes whole, packing/splitting toward `400` target / `600` hard-max (counting separators), adding `<= 50`-token section-scoped source overlap (`is_overlap` tagged), and preserving `table_headers`/`code_languages` metadata separately.
    - Added `services/wikime-ai/app/chunking/contextualizer.py` (`ChunkContextualizer`, `CHUNK_CONTEXTUALIZER_PROMPT_VERSION = "chunk_contextualizer_v1"`, `ChunkContextualizerOutput`, `ManifestChunkArtifact`, `build_deterministic_prefix`, `make_manifest_chunk_id`), exported alongside `v2_chunker` in `app/chunking/__init__.py`. Verifies optional `STRUCTURE_MODEL` prefixes with `wikime_db.contracts.resolve_evidence_span`, falling back safely to deterministic prefixes without mutating `exact_text`.
    - Added `services/wikime-ai/tests/test_v2_chunking.py` and `services/wikime-ai/tests/test_contextualizer.py`.
    - Updated `services/wikime-ai/docs/ARCHITECTURE.md`, `services/wikime-ai/docs/SCHEMAS_AND_PROMPTS.md`, `docs/AI_PLAN.md`, `plan_v1_044_text_knowledge_layer.md`, `docs/PROGRESS.md`, `SPRINT.md`, and `docs/history/ai-implementation/phase_03_parsing_chunking.md`.
- **Verification:**
  - `ruff check` (`wikime-db` + Phase 3 `wikime-ai` files): `All checks passed!`
  - `wikime-ai`: `213 passed, 3 xfailed in 22.18s`
  - `wikime-db`: `107 passed in 30.05s` (disposable PG 18)
  - `wikime-backend`: `111 passed in 30.38s` (disposable PG 18)
  - Root governance: `diff -u AGENTS.md GEMINI.md`, `validate-oci-secrets-map.py`, `git diff --check`
