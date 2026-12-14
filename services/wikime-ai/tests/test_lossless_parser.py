"""Unit tests for the lossless Markdown and plain-text structural parser."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.extraction import (
    VALID_LOSSLESS_BLOCK_TYPES,
    LosslessBlock,
    LosslessParsedDocument,
    parse_lossless_blocks,
)
from wikime_db.contracts import (
    ModelEvidenceRef,
    SourceBlockSpan,
    SourceBlockType,
    resolve_evidence_span,
)
from wikime_db.hashing import compute_exact_source_sha256


def _assert_exact_slices(doc: LosslessParsedDocument, raw: str) -> None:
    assert doc.source_text == raw
    assert doc.source_sha256 == compute_exact_source_sha256(raw)
    seen_ids: set[str] = set()
    prev_end = 0
    for idx, block in enumerate(doc.blocks):
        assert block.block_index == idx
        assert block.block_type in VALID_LOSSLESS_BLOCK_TYPES
        assert block.block_id not in seen_ids
        seen_ids.add(block.block_id)
        assert block.start >= prev_end
        assert block.start < block.end <= len(raw)
        assert raw[block.start : block.end] == block.text
        prev_end = block.end


def test_exact_slice_invariant_crlf_lf_unicode_and_trailing_spaces() -> None:
    raw = (
        "# Café ☕ Architecture   \r\n"
        "\r\n"
        "  Indent: नमस्ते 🙏 team moved 🚀 to Neon.   \r\n"
        "Second line with trailing spaces  \n"
        "\r\n"
        "Naïve résumé — mixed line endings.\r\n"
    )

    doc = parse_lossless_blocks(raw, document_title="Café Notes", file_extension=".md")
    _assert_exact_slices(doc, raw)

    assert len(doc.blocks) == 3
    heading, para1, para2 = doc.blocks
    assert heading.block_type == "heading"
    assert heading.text == "# Café ☕ Architecture   "
    assert heading.heading_path == ["Café ☕ Architecture"]
    assert heading.parent_block_id is None

    assert para1.block_type == "paragraph"
    assert para1.text == (
        "  Indent: नमस्ते 🙏 team moved 🚀 to Neon.   \r\n"
        "Second line with trailing spaces  "
    )
    assert "\r\n" in para1.text
    assert para1.parent_block_id == heading.block_id
    assert para1.heading_path == ["Café ☕ Architecture"]

    assert para2.block_type == "paragraph"
    assert para2.text == "Naïve résumé — mixed line endings."
    assert para2.parent_block_id == heading.block_id


def test_structural_recognition_headings_lists_code_and_tables() -> None:
    raw = (
        "Preamble before first heading.\n"
        "\n"
        "Main Title\n"
        "==========\n"
        "\n"
        "### Deep Section ###\n"
        "\n"
        "- Bullet one\n"
        "  continued bullet line\n"
        "  1. Nested ordered item\n"
        "- Bullet two\n"
        "\n"
        "1. First step\n"
        "2) Second step\n"
        "\n"
        "```python\n"
        "def greet():\n"
        "    # Not a markdown heading!\n"
        "\n"
        "    return 'hi'\n"
        "```\n"
        "\n"
        "~~~sql\n"
        "SELECT 1;\n"
        "~~~\n"
        "\n"
        "| Service | Port |\n"
        "| :--- | ---: |\n"
        "| wikime-ai | 8080 |\n"
        "| wikime-db | 5432 |\n"
        "\n"
        "Subheading\n"
        "----------\n"
        "\n"
        "> Quoted remark.\n"
        "\n"
        "---\n"
    )

    doc = parse_lossless_blocks(raw, file_extension=".md")
    _assert_exact_slices(doc, raw)

    types = [b.block_type for b in doc.blocks]
    assert types == [
        "paragraph",  # Preamble
        "heading",    # Main Title (setext H1)
        "heading",    # ### Deep Section ### (ATX H3)
        "list",       # Unordered + nested
        "list",       # Ordered
        "code",       # ```python
        "code",       # ~~~sql
        "table",      # Pipe table
        "heading",    # Subheading (setext H2)
        "plain",      # Blockquote -> plain
        "plain",      # Thematic break -> plain
    ]

    preamble = doc.blocks[0]
    assert preamble.heading_path == []
    assert preamble.parent_block_id is None

    h1 = doc.blocks[1]
    assert h1.metadata == {"style": "setext", "level": 1, "title": "Main Title"}
    assert h1.heading_path == ["Main Title"]
    assert h1.parent_block_id is None

    h3 = doc.blocks[2]
    assert h3.metadata == {"style": "atx", "level": 3, "title": "Deep Section"}
    assert h3.heading_path == ["Main Title", "Deep Section"]
    assert h3.parent_block_id == h1.block_id

    ul_block = doc.blocks[3]
    assert ul_block.metadata["ordered"] is False
    assert ul_block.metadata["item_count"] == 3
    assert ul_block.parent_block_id == h3.block_id

    ol_block = doc.blocks[4]
    assert ol_block.metadata["ordered"] is True
    assert ol_block.metadata["item_count"] == 2

    py_code = doc.blocks[5]
    assert py_code.metadata["language"] == "python"
    assert py_code.metadata["closed"] is True
    assert "# Not a markdown heading!" in py_code.text
    assert "\n\n" in py_code.text

    sql_code = doc.blocks[6]
    assert sql_code.metadata["language"] == "sql"
    assert sql_code.metadata["fence"] == "~~~"

    table_block = doc.blocks[7]
    assert table_block.metadata["header_lines"] == ["| Service | Port |"]
    assert table_block.metadata["delimiter_line"] == "| :--- | ---: |"
    assert table_block.metadata["columns"] == ["Service", "Port"]
    assert table_block.metadata["row_count"] == 2

    h2 = doc.blocks[8]
    assert h2.metadata == {"style": "setext", "level": 2, "title": "Subheading"}
    assert h2.heading_path == ["Main Title", "Subheading"]
    assert h2.parent_block_id == h1.block_id

    blockquote_block = doc.blocks[9]
    assert blockquote_block.metadata["syntax"] == "blockquote"
    assert blockquote_block.parent_block_id == h2.block_id

    hr_block = doc.blocks[10]
    assert hr_block.metadata["syntax"] == "thematic_break"


def test_repeated_headings_and_paragraphs_keep_distinct_locations_and_parents() -> None:
    raw = (
        "# Alpha\n"
        "\n"
        "## Notes\n"
        "\n"
        "Repeated sentence.\n"
        "\n"
        "## Notes\n"
        "\n"
        "Repeated sentence.\n"
        "\n"
        "# Beta\n"
        "\n"
        "## Notes\n"
        "\n"
        "Repeated sentence.\n"
    )

    doc = parse_lossless_blocks(raw)
    _assert_exact_slices(doc, raw)

    alpha_h1, notes_1, para_1, notes_2, para_2, beta_h1, notes_3, para_3 = doc.blocks

    assert len({notes_1.block_id, notes_2.block_id, notes_3.block_id}) == 3
    assert len({para_1.block_id, para_2.block_id, para_3.block_id}) == 3
    assert (notes_1.start, notes_1.end) != (notes_2.start, notes_2.end)
    assert (para_1.start, para_1.end) != (para_2.start, para_2.end)

    assert notes_1.parent_block_id == alpha_h1.block_id
    assert notes_2.parent_block_id == alpha_h1.block_id
    assert notes_3.parent_block_id == beta_h1.block_id

    assert para_1.parent_block_id == notes_1.block_id
    assert para_2.parent_block_id == notes_2.block_id
    assert para_3.parent_block_id == notes_3.block_id

    assert para_1.heading_path == ["Alpha", "Notes"]
    assert para_2.heading_path == ["Alpha", "Notes"]
    assert para_3.heading_path == ["Beta", "Notes"]


def test_plain_text_fallback_and_non_heading_edge_cases() -> None:
    txt_raw = "First plain paragraph.\r\n\r\nSecond plain paragraph.\r\n"
    txt_doc = parse_lossless_blocks(txt_raw, file_extension=".txt")
    _assert_exact_slices(txt_doc, txt_raw)
    assert [b.block_type for b in txt_doc.blocks] == ["plain", "plain"]
    assert all(b.metadata.get("syntax") == "plain_text" for b in txt_doc.blocks)

    edge_raw = (
        "#hashtag is not a heading\n"
        "###\n"
        "```inline``` on one line\n"
    )
    edge_doc = parse_lossless_blocks(edge_raw, file_extension=".md")
    _assert_exact_slices(edge_doc, edge_raw)
    assert len(edge_doc.blocks) == 1
    assert edge_doc.blocks[0].block_type == "paragraph"
    assert edge_doc.blocks[0].heading_path == []


def test_unclosed_code_fence_preserves_exact_slice() -> None:
    raw = "# Code\n\n```bash\necho hello\n# comment\n\n"
    doc = parse_lossless_blocks(raw)
    _assert_exact_slices(doc, raw)
    assert len(doc.blocks) == 2
    code_block = doc.blocks[1]
    assert code_block.block_type == "code"
    assert code_block.metadata["closed"] is False
    assert code_block.metadata["language"] == "bash"
    assert code_block.text == "```bash\necho hello\n# comment"


@pytest.mark.parametrize("whitespace_text", ["", " ", "\n\r\n", "  \t \r\n  "])
def test_whitespace_only_input_returns_zero_blocks_without_mutation(
    whitespace_text: str,
) -> None:
    doc = parse_lossless_blocks(whitespace_text)
    assert doc.blocks == ()
    assert doc.source_text == whitespace_text
    assert doc.source_sha256 == compute_exact_source_sha256(whitespace_text)
    assert doc.to_source_block_spans() == []


def test_to_source_block_spans_integrates_with_resolve_evidence_span() -> None:
    raw = (
        "# Alpha\r\n"
        "\r\n"
        "## Summary\r\n"
        "\r\n"
        "Deploy 🚀 target is alpha-home-01.\r\n"
        "\r\n"
        "# Beta\r\n"
        "\r\n"
        "## Summary\r\n"
        "\r\n"
        "Deploy 🚀 target is alpha-home-01.\r\n"
        "\r\n"
        "> Quoted plain fallback.\r\n"
    )
    doc = parse_lossless_blocks(raw)
    spans = doc.to_source_block_spans()
    assert all(isinstance(s, SourceBlockSpan) for s in spans)
    assert spans[-1].block_type == SourceBlockType.BLOCKQUOTE

    alpha_para = doc.blocks[2]
    beta_para = doc.blocks[5]

    resolved_alpha = resolve_evidence_span(
        raw,
        spans,
        ModelEvidenceRef(
            block_id=alpha_para.block_id,
            quotation="Deploy 🚀 target is alpha-home-01.",
        ),
        source_revision_id="rev-lossless-1",
    )
    resolved_beta = resolve_evidence_span(
        raw,
        spans,
        ModelEvidenceRef(
            block_id=beta_para.block_id,
            quotation="Deploy 🚀 target is alpha-home-01.",
        ),
        source_revision_id="rev-lossless-1",
    )

    assert raw[resolved_alpha.start : resolved_alpha.end] == "Deploy 🚀 target is alpha-home-01."
    assert raw[resolved_beta.start : resolved_beta.end] == "Deploy 🚀 target is alpha-home-01."
    assert resolved_alpha.start < resolved_beta.start
    assert resolved_alpha.heading_path == ["Alpha", "Summary"]
    assert resolved_beta.heading_path == ["Beta", "Summary"]


def test_lossless_block_rejects_mismatched_span_length() -> None:
    with pytest.raises(ValueError, match="len\\(text\\)"):
        LosslessBlock(
            block_id="blk_0000_s0_e5",
            block_index=0,
            block_type="paragraph",
            start=0,
            end=5,
            text="abc",
        )
