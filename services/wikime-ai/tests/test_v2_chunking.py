"""Unit tests for Phase 3 Stage 3.2 lossless bounded v2 chunker."""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

import pytest

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.chunking.tokenizer import PinnedLosslessTokenizer
from app.chunking.v2_chunker import (
    ChunkSourceSpan,
    V2BoundedChunker,
    V2Chunk,
    V2ChunkingResult,
)
from app.config import Settings
from app.extraction.lossless_parser import parse_lossless_blocks


def _assert_result_invariants(
    result: V2ChunkingResult,
    raw: str,
    tokenizer: PinnedLosslessTokenizer,
) -> None:
    assert result.source_text == raw
    for idx, chunk in enumerate(result.chunks):
        assert isinstance(chunk, V2Chunk)
        assert chunk.chunk_index == idx
        assert chunk.exact_token_count == tokenizer.count_tokens(chunk.exact_text)
        assert chunk.exact_token_count <= result.hard_max_tokens
        assert 0 <= chunk.overlap_token_count <= result.overlap_tokens
        assert chunk.source_spans

        prev_span_end = 0
        for span in chunk.source_spans:
            assert isinstance(span, ChunkSourceSpan)
            assert span.start >= prev_span_end
            assert span.start < span.end <= len(raw)
            assert raw[span.start : span.end] == span.text
            prev_span_end = span.end

        if not chunk.is_whole_note:
            expected_slice = raw[chunk.source_spans[0].start : chunk.source_spans[-1].end]
            assert chunk.exact_text == expected_slice


def test_empty_and_whitespace_documents_produce_zero_chunks() -> None:
    chunker = V2BoundedChunker()
    for raw in ("", "   \n\t\r\n  "):
        doc = parse_lossless_blocks(raw)
        result = chunker.chunk_document(doc)
        assert result.chunks == ()
        assert result.source_text == raw
        assert result.source_sha256 == doc.source_sha256


def test_from_settings_and_budget_validation() -> None:
    settings = Settings()
    chunker = V2BoundedChunker.from_settings(settings)
    assert chunker.target_tokens == 400
    assert chunker.hard_max_tokens == 600
    assert chunker.overlap_tokens == 50

    with pytest.raises(ValueError):
        V2BoundedChunker(target_tokens=0)
    with pytest.raises(ValueError):
        V2BoundedChunker(target_tokens=700, hard_max_tokens=600)
    with pytest.raises(ValueError):
        V2BoundedChunker(target_tokens=100, hard_max_tokens=200, overlap_tokens=100)
    with pytest.raises(ValueError):
        V2BoundedChunker(target_tokens=100, hard_max_tokens=200, overlap_tokens=-1)


def test_whole_note_preservation_under_hard_max_tokens() -> None:
    raw = (
        "# Service Runbook\n\n"
        "Primary database runs on Neon Postgres.\n\n"
        "## Endpoints\n\n"
        "- API gateway on port 8080\n"
        "- Worker queue on Redis\n\n"
        "| Service | Port |\n"
        "| --- | --- |\n"
        "| backend | 8000 |\n\n"
        "```bash\n"
        "echo ready\n"
        "```\n"
    )
    tokenizer = PinnedLosslessTokenizer()
    assert tokenizer.count_tokens(raw) <= 600

    doc = parse_lossless_blocks(raw, file_extension=".md")
    chunker = V2BoundedChunker(tokenizer=tokenizer)
    result = chunker.chunk_document(doc)
    _assert_result_invariants(result, raw, tokenizer)

    assert len(result.chunks) == 1
    chunk = result.chunks[0]
    assert chunk.is_whole_note is True
    assert chunk.exact_text == raw
    assert chunk.overlap_token_count == 0
    assert chunk.heading_path == doc.blocks[0].heading_path
    assert chunk.parent_block_id == doc.blocks[0].parent_block_id
    assert len(chunk.source_spans) == len(doc.blocks)
    assert all(not span.is_overlap for span in chunk.source_spans)
    assert [
        (s.start, s.end) for s in chunk.source_spans
    ] == [(b.start, b.end) for b in doc.blocks]
    assert "table_headers" in chunk.structural_metadata
    assert chunk.structural_metadata["table_headers"][0]["columns"] == ["Service", "Port"]
    assert "code_languages" in chunk.structural_metadata
    assert chunk.structural_metadata["code_languages"][0]["language"] == "bash"


def test_multi_chunk_packing_counts_separators_and_bounds() -> None:
    tokenizer = PinnedLosslessTokenizer()
    # Craft two paragraphs that individually fit under 400 tokens, and together
    # would exceed target_tokens (or hard_max_tokens) once separator "\n\n" is counted.
    para_unit = "alpha beta gamma delta epsilon zeta eta theta. "
    p1 = (para_unit * 38).strip()  # ~342 tokens
    p2 = (para_unit * 25).strip()  # ~225 tokens
    p3 = (para_unit * 25).strip()  # ~225 tokens
    raw = f"{p1}\n\n{p2}\n\n{p3}"

    assert tokenizer.count_tokens(raw) > 600
    doc = parse_lossless_blocks(raw)
    chunker = V2BoundedChunker(target_tokens=400, hard_max_tokens=600, overlap_tokens=50, tokenizer=tokenizer)
    result = chunker.chunk_document(doc)
    _assert_result_invariants(result, raw, tokenizer)

    assert len(result.chunks) >= 3
    for chunk in result.chunks:
        assert not chunk.is_whole_note
        assert 1 <= chunk.exact_token_count <= 600

    # Verify separator counting specifically: a_toks + b_toks <= target_tokens,
    # while count_tokens(a + "\n\n" + b) > hard_max_tokens.
    a = "alpha beta gamma delta epsilon zeta eta theta iota kappa"
    b = "lambda mu nu xi omicron pi rho sigma tau upsilon phi"
    sep_raw = f"{a}\n\n{b}"
    a_toks = tokenizer.count_tokens(a)
    b_toks = tokenizer.count_tokens(b)
    sep_raw_toks = tokenizer.count_tokens(sep_raw)
    assert sep_raw_toks > a_toks + b_toks
    tight_limit = a_toks + b_toks
    small_chunker = V2BoundedChunker(
        target_tokens=tight_limit,
        hard_max_tokens=tight_limit,
        overlap_tokens=0,
        tokenizer=tokenizer,
    )
    sep_doc = parse_lossless_blocks(sep_raw)
    sep_result = small_chunker.chunk_document(sep_doc)
    _assert_result_invariants(sep_result, sep_raw, tokenizer)
    assert len(sep_result.chunks) == 2
    assert all(c.exact_token_count <= tight_limit for c in sep_result.chunks)


def test_oversized_unicode_devanagari_emoji_and_unbroken_token_splitting() -> None:
    tokenizer = PinnedLosslessTokenizer()
    sentence = (
        "Café naïve résumé — नमस्ते 🚀 दुनिया! "
        "यह अनुभाग बिल्कुल सटीक ऑफ़सेट के साथ विभाजित होना चाहिए। "
    )
    long_prose = (sentence * 45).strip()
    unbroken = "नमस्ते🚀" * 250
    raw = f"{long_prose}\r\n\r\n{unbroken}"

    assert tokenizer.count_tokens(long_prose) > 600
    assert tokenizer.count_tokens(unbroken) > 600

    doc = parse_lossless_blocks(raw)
    chunker = V2BoundedChunker(tokenizer=tokenizer)
    result = chunker.chunk_document(doc)
    _assert_result_invariants(result, raw, tokenizer)

    primary_spans = [
        span
        for chunk in result.chunks
        for span in chunk.source_spans
        if not span.is_overlap
    ]
    assert len(result.chunks) >= 3
    # Every block's exact characters must be recovered losslessly from primary spans.
    for block in doc.blocks:
        block_primary = [s for s in primary_spans if s.block_id == block.block_id]
        assert block_primary[0].start == block.start
        assert block_primary[-1].end == block.end
        assert "".join(s.text for s in block_primary) == block.text


def test_section_scoped_overlap_and_no_cross_section_bleed() -> None:
    tokenizer = PinnedLosslessTokenizer()
    sec_a_p1 = ("Section Alpha discusses authentication tokens and rotation schedules. " * 25).strip()
    sec_a_p2 = ("Section Alpha also documents vault verification commands in detail. " * 25).strip()
    sec_a_p3 = ("Section Alpha concludes with audit logging invariants for compliance. " * 25).strip()
    sec_b_p1 = ("Section Beta covers Kubernetes ingress routing and TLS certificates. " * 25).strip()
    sec_b_p2 = ("Section Beta explains health probes and readiness checks for workers. " * 25).strip()

    raw = (
        "## Section A\n\n"
        f"{sec_a_p1}\n\n"
        f"{sec_a_p2}\n\n"
        f"{sec_a_p3}\n\n"
        "## Section B\n\n"
        f"{sec_b_p1}\n\n"
        f"{sec_b_p2}\n"
    )
    doc = parse_lossless_blocks(raw, file_extension=".md")
    chunker = V2BoundedChunker(target_tokens=400, hard_max_tokens=600, overlap_tokens=50, tokenizer=tokenizer)
    result = chunker.chunk_document(doc)
    _assert_result_invariants(result, raw, tokenizer)

    sec_a_chunks = [c for c in result.chunks if c.heading_path == ["Section A"]]
    sec_b_chunks = [c for c in result.chunks if c.heading_path == ["Section B"]]
    assert len(sec_a_chunks) >= 2
    assert len(sec_b_chunks) >= 2

    # Same-section continuation chunks get bounded overlap <= 50 tokens.
    assert sec_a_chunks[0].overlap_token_count == 0
    assert any(0 < c.overlap_token_count <= 50 for c in sec_a_chunks[1:])
    assert any(0 < c.overlap_token_count <= 50 for c in sec_b_chunks[1:])

    # First chunk of Section B MUST have zero overlap from Section A.
    first_b = sec_b_chunks[0]
    assert first_b.overlap_token_count == 0
    assert all(not span.is_overlap for span in first_b.source_spans)
    assert all(span.heading_path == ["Section B"] for span in first_b.source_spans)
    assert "Section Alpha" not in first_b.exact_text

    # No chunk ever mixes heading paths across its spans.
    for chunk in result.chunks:
        assert all(span.heading_path == chunk.heading_path for span in chunk.source_spans)


def test_overlap_span_tagging_allows_deterministic_deduplication() -> None:
    tokenizer = PinnedLosslessTokenizer()
    sentences = [f"Fact number {i:03d} records deterministic provenance in storage." for i in range(60)]
    raw = "## Provenance\n\n" + " ".join(sentences)
    doc = parse_lossless_blocks(raw, file_extension=".md")

    chunker = V2BoundedChunker(target_tokens=150, hard_max_tokens=220, overlap_tokens=30, tokenizer=tokenizer)
    result = chunker.chunk_document(doc)
    _assert_result_invariants(result, raw, tokenizer)
    assert len(result.chunks) >= 3
    assert any(c.overlap_token_count > 0 for c in result.chunks[1:])

    # Deduplicating by is_overlap=False recovers exact non-overlapping primary intervals.
    primary_spans = [
        span
        for chunk in result.chunks
        for span in chunk.source_spans
        if not span.is_overlap
    ]
    overlap_spans = [
        span
        for chunk in result.chunks
        for span in chunk.source_spans
        if span.is_overlap
    ]
    assert overlap_spans

    # Primary intervals are strictly ordered and cover every block completely without duplicates.
    for prev, nxt in itertools.pairwise(primary_spans):
        assert prev.end <= nxt.start

    primary_intervals = {(s.start, s.end) for s in primary_spans}
    assert len(primary_intervals) == len(primary_spans)

    for block in doc.blocks:
        block_primary = [s for s in primary_spans if s.block_id == block.block_id]
        assert "".join(s.text for s in block_primary) == block.text

    # Every overlap span sits inside an earlier primary span's range.
    for ov in overlap_spans:
        assert any(p.start <= ov.start and ov.end <= p.end for p in primary_spans)


def test_oversized_table_and_code_preserve_structural_metadata_without_mutating_exact_text() -> None:
    tokenizer = PinnedLosslessTokenizer()
    table_rows = [
        f"| svc-{i:03d} | https://internal-{i:03d}.example.com/v2/health | active | region-us-east |"
        for i in range(45)
    ]
    table_md = "\n".join(
        [
            "| Service | Endpoint | Status | Region |",
            "| --- | --- | --- | --- |",
            *table_rows,
        ]
    )
    code_lines = [
        f"def handler_{i:03d}(payload: dict[str, str]) -> str:\n"
        f"    return f'processed-{{payload.get(\"id\", \"{i:03d}\")}}'"
        for i in range(45)
    ]
    code_md = "```python\n" + "\n".join(code_lines) + "\n```"

    raw = f"## Inventory\n\n{table_md}\n\n## Handlers\n\n{code_md}\n"
    doc = parse_lossless_blocks(raw, file_extension=".md")

    chunker = V2BoundedChunker(target_tokens=400, hard_max_tokens=600, overlap_tokens=50, tokenizer=tokenizer)
    result = chunker.chunk_document(doc)
    _assert_result_invariants(result, raw, tokenizer)

    table_block = next(b for b in doc.blocks if b.block_type == "table")
    code_block = next(b for b in doc.blocks if b.block_type == "code")

    table_chunks = [
        c for c in result.chunks if any(s.block_id == table_block.block_id for s in c.source_spans)
    ]
    code_chunks = [
        c for c in result.chunks if any(s.block_id == code_block.block_id for s in c.source_spans)
    ]
    assert len(table_chunks) >= 2
    assert len(code_chunks) >= 2

    # Continuation chunks of the table must NOT synthesize/prepend header lines into exact_text,
    # while still exposing table_headers in structural_metadata.
    for t_chunk in table_chunks:
        assert "table_headers" in t_chunk.structural_metadata
        headers = t_chunk.structural_metadata["table_headers"]
        assert len(headers) == 1
        assert headers[0]["block_id"] == table_block.block_id
        assert headers[0]["header_lines"] == ["| Service | Endpoint | Status | Region |"]
        assert headers[0]["delimiter_line"] == "| --- | --- | --- | --- |"
        assert headers[0]["columns"] == ["Service", "Endpoint", "Status", "Region"]
    assert "| Service | Endpoint | Status | Region |" not in table_chunks[-1].exact_text

    # Continuation chunks of the code block preserve language metadata without mutating exact_text.
    for c_chunk in code_chunks:
        assert "code_languages" in c_chunk.structural_metadata
        langs = c_chunk.structural_metadata["code_languages"]
        assert len(langs) == 1
        assert langs[0]["block_id"] == code_block.block_id
        assert langs[0]["language"] == "python"
    assert "```python" not in code_chunks[-1].exact_text


def test_oversized_list_and_fallback_tokenizer_invariants() -> None:
    items = [
        f"- Item {i:03d}: verify deployment checksum and rollout status for shard {i:03d} 🚀"
        for i in range(60)
    ]
    raw = "# Checklist\n\n" + "\n".join(items)
    doc = parse_lossless_blocks(raw, file_extension=".md")

    fallback_tokenizer = PinnedLosslessTokenizer(allow_cached_tiktoken=False)
    assert fallback_tokenizer.using_fallback is True
    chunker = V2BoundedChunker(
        target_tokens=400, hard_max_tokens=600, overlap_tokens=50, tokenizer=fallback_tokenizer
    )
    result = chunker.chunk_document(doc)
    _assert_result_invariants(result, raw, fallback_tokenizer)
    assert len(result.chunks) >= 2

    list_block = next(b for b in doc.blocks if b.block_type == "list")
    list_primary = [
        s
        for c in result.chunks
        for s in c.source_spans
        if not s.is_overlap and s.block_id == list_block.block_id
    ]
    assert "".join(s.text for s in list_primary) == list_block.text
