"""Parameterized tests for Phase 6 extended file extraction, chunking, and line provenance."""

from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

_TESTS_DIR = Path(__file__).resolve().parent
_SERVICE_ROOT = _TESTS_DIR.parent
for _p in (_SERVICE_ROOT, _TESTS_DIR):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.chunking import TokenAwareChunker  # noqa: E402
from app.extraction import (  # noqa: E402
    EXTRACTION_INVALID_ENCODING,
    EXTRACTION_UNSUPPORTED_TYPE,
    MIME_CODE,
    MIME_MARKDOWN,
    SUPPORTED_CODE_EXTENSIONS,
    SUPPORTED_EXTENSIONLESS_FILENAMES,
    CodeStructuredTextExtractor,
    ExtractionError,
    ExtractorFactory,
    TextMarkdownExtractor,
)
from app.rag.retriever import RetrievedPassage  # noqa: E402

ALL_PHASE6_FILENAMES: list[str] = [
    *[f"sample{ext}" for ext in sorted(SUPPORTED_CODE_EXTENSIONS)],
    *sorted(SUPPORTED_EXTENSIONLESS_FILENAMES),
]


@pytest.mark.parametrize("filename", ALL_PHASE6_FILENAMES)
def test_all_allowlisted_code_and_structured_filenames_extract_losslessly(filename: str) -> None:
    sample_text = (
        "# comment that is not a markdown heading\n"
        "\tindented_line = 'café 🚀'\r\n"
        "  two_spaces_preserved   \n"
        "line_four()\n"
    )
    raw_bytes = ("\ufeff" + sample_text).encode("utf-8")

    factory = ExtractorFactory()
    detected_mime = factory.detect_mime(raw_bytes, filename=filename, declared_mime="application/octet-stream")
    assert detected_mime == MIME_CODE

    extractor = factory.create(detected_mime)
    assert isinstance(extractor, CodeStructuredTextExtractor)

    result = extractor.extract(raw_bytes, filename=filename, detected_mime=detected_mime)
    assert result.text == sample_text
    assert result.char_count == len(sample_text)
    assert result.metadata["is_code"] is True
    assert result.metadata["preserve_whitespace"] is True
    assert result.metadata["source_extension"]
    assert result.metadata["language"]
    assert len(result.blocks) == 1
    blk = result.blocks[0]
    assert blk.is_heading is False
    assert blk.line_start == 1
    assert blk.line_end == 4
    assert result.text[blk.char_start : blk.char_end] == blk.text

    chunker = TokenAwareChunker(target_tokens=400, overlap_tokens=50)
    chunks = chunker.chunk_extraction(result, source_filename=filename)
    assert len(chunks) == 1
    assert chunks[0].text == sample_text
    assert chunks[0].line_start == 1
    assert chunks[0].line_end == 4
    assert chunks[0].source_filename == filename


def test_code_extractor_splits_bounded_line_ranges_and_chunker_preserves_line_provenance() -> None:
    lines = [f"def fn_{i}():\n\treturn {i}  # comment #{i}\n" for i in range(1, 61)]
    source = "".join(lines)
    extractor = CodeStructuredTextExtractor(max_lines_per_block=40, max_chars_per_block=4000)
    result = extractor.extract(source.encode("utf-8"), filename="module.py")

    assert len(result.blocks) == 3
    assert (result.blocks[0].line_start, result.blocks[0].line_end) == (1, 40)
    assert (result.blocks[1].line_start, result.blocks[1].line_end) == (41, 80)
    assert (result.blocks[2].line_start, result.blocks[2].line_end) == (81, 120)
    assert "".join(b.text for b in result.blocks) == source

    chunker = TokenAwareChunker(target_tokens=80, overlap_tokens=15)
    chunks = chunker.chunk_extraction(result, source_filename="module.py")
    assert len(chunks) >= 3
    assert all(c.line_start is not None and c.line_end is not None for c in chunks)
    assert chunks[0].line_start == 1
    assert chunks[-1].line_end == 120
    assert all("\treturn " in c.text or "def fn_" in c.text for c in chunks)

    # Line provenance carries into RetrievedPassage.to_citation_dict
    passage = RetrievedPassage(
        chunk_id=str(uuid.uuid4()),
        item_id=str(uuid.uuid4()),
        item_version_id=str(uuid.uuid4()),
        chunk_index=chunks[0].chunk_index,
        title="module.py",
        filename="module.py",
        page_number=None,
        section_heading=None,
        chunk_text=chunks[0].text,
        token_count=chunks[0].token_count,
        rerank_score=0.9,
        rrf_score=0.03,
        line_start=chunks[0].line_start,
        line_end=chunks[0].line_end,
    )
    cit = passage.to_citation_dict("E1")
    assert cit["line_start"] == chunks[0].line_start
    assert cit["line_end"] == chunks[0].line_end


def test_markdown_fenced_code_blocks_preserve_indentation_and_ignore_hash_headings() -> None:
    md_text = (
        "# Real Heading\n\n"
        "```python\n"
        "# Not a Markdown Heading\n"
        "def greet():\n"
        "    return '  padded  '\n\n"
        "    # indented comment\n"
        "```\n\n"
        "~~~bash\n"
        "# Also not a heading\n"
        "echo ok\n"
        "~~~\n\n"
        "After fence paragraph.\n"
    )
    extractor = TextMarkdownExtractor()
    result = extractor.extract(md_text.encode("utf-8"), filename="guide.md", detected_mime=MIME_MARKDOWN)

    headings = [b for b in result.blocks if b.is_heading]
    assert [h.text for h in headings] == ["# Real Heading"]

    py_block = next(b for b in result.blocks if "def greet():" in b.text)
    assert "    return '  padded  '" in py_block.text
    assert "\n\n    # indented comment\n" in py_block.text
    assert py_block.section_heading == "Real Heading"
    assert py_block.line_start is not None and py_block.line_end is not None

    bash_block = next(b for b in result.blocks if "echo ok" in b.text)
    assert "# Also not a heading" in bash_block.text
    assert bash_block.is_heading is False


def test_code_validation_rejects_spoofed_binary_invalid_utf8_unsupported_ext_and_handles_empty() -> None:
    factory = ExtractorFactory()

    # Binary PNG/ELF/NUL renamed to .py
    with pytest.raises(ExtractionError) as png_exc:
        factory.detect_mime(b"\x89PNG\r\n\x1a\npayload", filename="evil.py")
    assert png_exc.value.code == EXTRACTION_UNSUPPORTED_TYPE

    with pytest.raises(ExtractionError) as elf_exc:
        factory.detect_mime(b"\x7fELF\x02\x01\x01", filename="evil.py")
    assert elf_exc.value.code == EXTRACTION_UNSUPPORTED_TYPE

    with pytest.raises(ExtractionError) as nul_exc:
        factory.detect_mime(b"print('hi')\x00", filename="evil.py")
    assert nul_exc.value.code == EXTRACTION_INVALID_ENCODING

    # Invalid UTF-8
    with pytest.raises(ExtractionError) as utf_exc:
        factory.detect_mime(b"\xff\xfe\xfd", filename="bad.ts")
    assert utf_exc.value.code == EXTRACTION_INVALID_ENCODING

    # Unsupported extension
    with pytest.raises(ExtractionError) as ext_exc:
        factory.detect_mime(b"hello", filename="notes.exe")
    assert ext_exc.value.code == EXTRACTION_UNSUPPORTED_TYPE

    # Empty file extracts with char_count == 0 and zero blocks
    empty_res = CodeStructuredTextExtractor().extract(b"", filename="empty.py")
    assert empty_res.text == ""
    assert empty_res.char_count == 0
    assert empty_res.blocks == []
