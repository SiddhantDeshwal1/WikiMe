"""Lossless structural parser for Markdown and plain-text source documents.

Implements Phase 3 Stage 3.1 tasks:
- P03.S1.T2: Parse text and Markdown into ordered structural blocks
  (``heading``, ``paragraph``, ``list``, ``code``, ``table``, ``plain``)
  while preserving exact half-open Unicode code-point ``[start, end)`` slices
  into the unmodified ``source_text``.
- P03.S1.T3: Maintain active heading hierarchy (``heading_path``) and
  per-location ``parent_block_id`` links via an explicit heading stack, never
  by global heading-name matching.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from wikime_db.contracts import SourceBlockSpan, SourceBlockType
from wikime_db.hashing import compute_exact_source_sha256

LosslessBlockType = Literal[
    "heading",
    "paragraph",
    "list",
    "code",
    "table",
    "plain",
]

VALID_LOSSLESS_BLOCK_TYPES: frozenset[str] = frozenset(
    {"heading", "paragraph", "list", "code", "table", "plain"}
)

_ATX_HEADING_RE = re.compile(r"^[ \t]{0,3}(#{1,6})(?:[ \t]+(.*?))?[ \t]*$")
_SETEXT_UNDERLINE_RE = re.compile(r"^[ \t]{0,3}(=+|-+)[ \t]*$")
_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})(.*)$")
_FENCE_CLOSE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})[ \t]*$")
_THEMATIC_BREAK_RE = re.compile(
    r"^[ \t]{0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$"
)
_UNORDERED_LIST_RE = re.compile(r"^([ \t]*)([-*+])(?:([ \t]+)(.*)|[ \t]*)$")
_ORDERED_LIST_RE = re.compile(r"^([ \t]*)(\d{1,9})([.)])(?:([ \t]+)(.*)|[ \t]*)$")
_BLOCKQUOTE_RE = re.compile(r"^[ \t]{0,3}>")
_TABLE_CELL_DELIM_RE = re.compile(r"^:?-{1,}:?$")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\((https?://[^)\s]+)\)")
_BARE_URL_RE = re.compile(r"(?<!\()(https?://[^\s<>)\]]+)")
_STRIKETHROUGH_RE = re.compile(r"~~(.+?)~~")
_INLINE_EMPH_HEADER_RE = re.compile(
    r"^\s*(?:(?:\*\*|\*)([^*\n]{3,120})(?:\*\*|\*)\s*:?|\*\*([^*\n]{2,40}:?)\*\*\s+([^\n]{3,160}))\s*$"
)

_STRUCTURAL_MARKDOWN_TYPES: frozenset[str] = frozenset(
    {"heading", "list", "code", "table"}
)


@dataclass(frozen=True, slots=True)
class _RawLine:
    start: int
    end: int
    content_end: int
    content: str


@dataclass(frozen=True, slots=True)
class _HeadingEntry:
    level: int
    title: str
    block_id: str


def _make_block_id(block_index: int, start: int, end: int) -> str:
    """Return a deterministic location-based identifier for a block."""
    return f"blk_{block_index:04d}_s{start}_e{end}"


def _scan_raw_lines(source_text: str) -> list[_RawLine]:
    """Split ``source_text`` preserving exact Unicode code-point offsets."""
    lines: list[_RawLine] = []
    cursor = 0
    for raw_line in source_text.splitlines(keepends=True):
        line_start = cursor
        line_end = line_start + len(raw_line)
        if raw_line.endswith("\r\n"):
            content = raw_line[:-2]
        elif raw_line.endswith(("\n", "\r")):
            content = raw_line[:-1]
        else:
            parts = raw_line.splitlines(keepends=False)
            content = parts[0] if parts else ""
        content_end = line_start + len(content)
        lines.append(
            _RawLine(
                start=line_start,
                end=line_end,
                content_end=content_end,
                content=content,
            )
        )
        cursor = line_end
    return lines


def _parse_atx_heading(content: str) -> tuple[int, str] | None:
    """Return ``(level, title)`` for a non-empty ATX heading line, else ``None``."""
    match = _ATX_HEADING_RE.match(content)
    if not match:
        return None
    level = len(match.group(1))
    raw_title = (match.group(2) or "").strip()
    if not raw_title:
        return None
    if set(raw_title) == {"#"}:
        return None
    title = re.sub(r"[ \t]+#+$", "", raw_title).strip()
    if not title:
        return None
    return level, title


def _parse_fence_open(content: str) -> tuple[str, int, str, str | None] | None:
    """Return ``(fence_char, fence_len, info_string, language)`` if line opens a fence."""
    match = _FENCE_OPEN_RE.match(content)
    if not match:
        return None
    fence = match.group(1)
    fence_char = fence[0]
    info_raw = match.group(2)
    if fence_char == "`" and "`" in info_raw:
        return None
    info_string = info_raw.strip()
    language = info_string.split()[0] if info_string else None
    return fence_char, len(fence), info_string, language


def _is_fence_close(content: str, fence_char: str, fence_len: int) -> bool:
    """Return ``True`` if ``content`` closes the active code fence."""
    match = _FENCE_CLOSE_RE.match(content)
    if not match:
        return False
    marker = match.group(1)
    return marker[0] == fence_char and len(marker) >= fence_len


def _extract_links(text: str, base_offset: int = 0) -> list[dict[str, Any]]:
    """Extract markdown and bare HTTP(S) links with exact source offsets."""
    links: list[dict[str, Any]] = []
    occupied: list[tuple[int, int]] = []
    for match in _MD_LINK_RE.finditer(text):
        s, e = match.span()
        occupied.append((s, e))
        links.append(
            {
                "label": match.group(1).strip() or None,
                "url": match.group(2).strip(),
                "start": base_offset + s,
                "end": base_offset + e,
            }
        )
    for match in _BARE_URL_RE.finditer(text):
        s, e = match.span()
        if any(os_ <= s and e <= oe for os_, oe in occupied):
            continue
        url = match.group(1).rstrip(".,;:!?")
        links.append(
            {
                "label": None,
                "url": url,
                "start": base_offset + s,
                "end": base_offset + s + len(url),
            }
        )
    links.sort(key=lambda item: item["start"])
    return links


def _extract_strikethroughs(text: str, base_offset: int = 0) -> list[dict[str, Any]]:
    """Extract verbatim ~~strikethrough~~ spans with offsets and inner text."""
    spans: list[dict[str, Any]] = []
    for match in _STRIKETHROUGH_RE.finditer(text):
        s, e = match.span()
        spans.append(
            {
                "text": match.group(0),
                "inner_text": match.group(1).strip(),
                "start": base_offset + s,
                "end": base_offset + e,
            }
        )
    return spans


def _is_link_only_text(text: str, links: list[dict[str, Any]]) -> bool:
    """Return True when non-whitespace text consists solely of links and list markers."""
    if not links:
        return False
    stripped = _MD_LINK_RE.sub("", text)
    stripped = _BARE_URL_RE.sub("", stripped)
    stripped = re.sub(r"(?m)^\s*(?:[-*+]|\d{1,9}[.)])\s*", "", stripped)
    stripped = re.sub(r"[\s\-:|()\[\]]+", "", stripped)
    return stripped == ""


def _extract_list_items_metadata(block_text: str, base_offset: int) -> list[dict[str, Any]]:
    """Parse list items losslessly, distinguishing filled, empty slots, links, and strikethroughs."""
    items: list[dict[str, Any]] = []
    cursor = 0
    for raw_line in block_text.splitlines(keepends=True):
        line_start = base_offset + cursor
        cursor += len(raw_line)
        content = raw_line.rstrip("\r\n")
        m_unord = _UNORDERED_LIST_RE.match(content)
        m_ord = _ORDERED_LIST_RE.match(content) if not m_unord else None
        if m_unord:
            marker = m_unord.group(2)
            body = (m_unord.group(4) or "").strip()
            ordered = False
        elif m_ord:
            marker = m_ord.group(2)
            body = (m_ord.group(5) or "").strip()
            ordered = True
        else:
            if items and content.strip():
                prev = items[-1]
                prev["raw_text"] = (prev["raw_text"] + "\n" + content.strip()).strip()
                prev["clean_text"] = prev["raw_text"].replace("~~", "").strip()
                prev["is_empty"] = prev["clean_text"] == ""
            continue
        strikes = _extract_strikethroughs(body, line_start)
        links = _extract_links(body, line_start)
        items.append(
            {
                "marker": marker,
                "ordered": ordered,
                "raw_text": body,
                "clean_text": body.replace("~~", "").strip(),
                "is_empty": body == "",
                "is_struck_through": bool(strikes),
                "links": links,
                "start": line_start,
                "end": base_offset + cursor,
            }
        )
    return items


def _enrich_block_metadata(
    block_type: LosslessBlockType,
    block_text: str,
    start: int,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """Attach deterministic source-derived structural metadata without mutating text."""
    enriched = dict(metadata)
    links = _extract_links(block_text, start)
    if links:
        enriched["links"] = links
        if _is_link_only_text(block_text, links):
            enriched["is_link_only"] = True
    strikes = _extract_strikethroughs(block_text, start)
    if strikes:
        enriched["strikethrough_spans"] = strikes
    if block_type == "list":
        list_items = _extract_list_items_metadata(block_text, start)
        if list_items:
            enriched["list_items"] = list_items
            empty_markers = [it["marker"] for it in list_items if it["is_empty"]]
            if empty_markers:
                enriched["empty_slot_markers"] = empty_markers
            if any(it["is_struck_through"] for it in list_items):
                enriched["has_struck_through_items"] = True
    elif block_type == "paragraph" and "\n" not in block_text.strip():
        m_hdr = _INLINE_EMPH_HEADER_RE.match(block_text.strip())
        if m_hdr:
            if m_hdr.group(1):
                title_val = m_hdr.group(1).strip()
            else:
                label = (m_hdr.group(2) or "").strip().rstrip(":").casefold()
                rest = (m_hdr.group(3) or "").strip()
                # Treat labeled title lines ('**Title:** ...', '**Section:** ...') as inline subheaders
                title_val = rest if label in {"title", "section", "topic", "subject", "heading"} else ""
            if title_val:
                enriched["is_inline_subheader"] = True
                enriched["inline_subheader_title"] = title_val
    return enriched


def _parse_list_marker(content: str) -> tuple[bool, int] | None:
    """Return ``(ordered, indent_width)`` if ``content`` starts a list item."""
    if _THEMATIC_BREAK_RE.match(content):
        return None
    unordered = _UNORDERED_LIST_RE.match(content)
    if unordered:
        return False, len(unordered.group(1).expandtabs(4))
    ordered = _ORDERED_LIST_RE.match(content)
    if ordered:
        return True, len(ordered.group(1).expandtabs(4))
    return None


def _split_pipe_cells(line: str) -> list[str]:
    """Split a Markdown pipe-table row into trimmed cells."""
    stripped = line.strip().removeprefix("|").removesuffix("|")
    return [cell.strip() for cell in stripped.split("|")]


def _is_table_delimiter_row(content: str) -> bool:
    """Return ``True`` if ``content`` is a valid GFM pipe-table separator row."""
    if "|" not in content or "-" not in content:
        return False
    stripped = content.strip()
    if not stripped:
        return False
    cells = _split_pipe_cells(stripped)
    if not cells:
        return False
    return all(bool(_TABLE_CELL_DELIM_RE.match(cell)) for cell in cells)


def _is_table_start(lines: list[_RawLine], idx: int) -> bool:
    """Return ``True`` if ``lines[idx]`` and ``lines[idx + 1]`` start a pipe table."""
    if idx + 1 >= len(lines):
        return False
    header = lines[idx].content
    if not header.strip() or "|" not in header:
        return False
    if _parse_fence_open(header) is not None or _BLOCKQUOTE_RE.match(header):
        return False
    return _is_table_delimiter_row(lines[idx + 1].content)


def _is_special_block_start(lines: list[_RawLine], idx: int) -> bool:
    """Return ``True`` if ``lines[idx]`` starts a non-paragraph structural block."""
    content = lines[idx].content
    if not content.strip():
        return True
    if _parse_fence_open(content) is not None:
        return True
    if _parse_atx_heading(content) is not None:
        return True
    if _THEMATIC_BREAK_RE.match(content):
        return True
    if _BLOCKQUOTE_RE.match(content):
        return True
    if _parse_list_marker(content) is not None:
        return True
    return bool(_is_table_start(lines, idx))


class LosslessBlock(BaseModel):
    """Exact-slice structural block emitted by :func:`parse_lossless_blocks`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    block_id: str = Field(min_length=1)
    block_index: int = Field(ge=0)
    block_type: LosslessBlockType
    heading_path: list[str] = Field(default_factory=list)
    parent_block_id: str | None = None
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    text: str = Field(min_length=1)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_span(self) -> LosslessBlock:
        if not self.block_id.strip() or any(ch.isspace() for ch in self.block_id):
            raise ValueError("block_id must be non-empty and contain no whitespace.")
        if self.start >= self.end:
            raise ValueError("LosslessBlock requires start < end.")
        if (self.end - self.start) != len(self.text):
            raise ValueError(
                "LosslessBlock (end - start) must equal len(text) in Unicode code points."
            )
        if not self.text.strip():
            raise ValueError("LosslessBlock text must not be empty or whitespace-only.")
        return self

    def to_source_block_span(self) -> SourceBlockSpan:
        """Convert this block into a shared :class:`wikime_db.contracts.SourceBlockSpan`."""
        if self.block_type == "heading":
            contract_type = SourceBlockType.HEADING
        elif self.block_type == "paragraph":
            contract_type = SourceBlockType.PARAGRAPH
        elif self.block_type == "list":
            contract_type = SourceBlockType.LIST
        elif self.block_type == "code":
            contract_type = SourceBlockType.CODE
        elif self.block_type == "table":
            contract_type = SourceBlockType.TABLE
        elif self.block_type == "plain":
            contract_type = (
                SourceBlockType.BLOCKQUOTE
                if self.metadata.get("syntax") == "blockquote"
                else SourceBlockType.PARAGRAPH
            )
        else:  # pragma: no cover - guarded by Literal validation
            raise ValueError(f"Unsupported block_type: {self.block_type!r}")

        return SourceBlockSpan(
            block_id=self.block_id,
            block_type=contract_type,
            heading_path=list(self.heading_path),
            start=self.start,
            end=self.end,
            text=self.text,
        )


class LosslessParsedDocument(BaseModel):
    """Lossless parsed representation of an unmodified source document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_text: str
    blocks: tuple[LosslessBlock, ...] = ()
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    document_title: str | None = None
    file_extension: str | None = None

    @model_validator(mode="after")
    def _validate_document_invariants(self) -> LosslessParsedDocument:
        expected_sha = compute_exact_source_sha256(self.source_text)
        if self.source_sha256 != expected_sha:
            raise ValueError("source_sha256 does not match exact source_text SHA-256.")

        source_len = len(self.source_text)
        for expected_idx, block in enumerate(self.blocks):
            if block.block_index != expected_idx:
                raise ValueError(
                    f"Block index mismatch: expected {expected_idx}, got {block.block_index}."
                )
            if block.end > source_len:
                raise ValueError(
                    f"Block {block.block_id!r} end offset {block.end} exceeds source length {source_len}."
                )
            if self.source_text[block.start : block.end] != block.text:
                raise ValueError(
                    f"Block {block.block_id!r} text does not match source_text[{block.start}:{block.end}]."
                )
        return self

    def to_source_block_spans(self) -> list[SourceBlockSpan]:
        """Return all parsed blocks converted to :class:`SourceBlockSpan` objects."""
        return [block.to_source_block_span() for block in self.blocks]


def parse_lossless_blocks(
    source_text: str,
    *,
    document_title: str | None = None,
    file_extension: str | None = None,
) -> LosslessParsedDocument:
    """Parse ``source_text`` into ordered lossless structural blocks.

    Guarantees:
    - ``source_text`` is never mutated (CRLF, LF, trailing spaces, Unicode, and
      indentation are preserved byte-for-byte / code-point-for-code-point).
    - Every emitted block satisfies ``source_text[b.start:b.end] == b.text``.
    - Whitespace-only input returns an empty ``blocks`` tuple.
    - Heading hierarchy and ``parent_block_id`` links are tracked via an
      explicit stack, ensuring repeated identical headings or paragraphs retain
      distinct locations and ancestry.
    """
    if not isinstance(source_text, str):
        raise TypeError(f"source_text must be str, got {type(source_text).__name__}")

    source_sha256 = compute_exact_source_sha256(source_text)
    if not source_text or not source_text.strip():
        return LosslessParsedDocument(
            source_text=source_text,
            blocks=(),
            source_sha256=source_sha256,
            document_title=document_title,
            file_extension=file_extension,
        )

    lines = _scan_raw_lines(source_text)
    heading_stack: list[_HeadingEntry] = []
    blocks: list[LosslessBlock] = []
    pending_empty_sibling_heading: tuple[int, str] | None = None
    active_sibling_context_headings: list[str] = []

    def _emit_block(
        block_type: LosslessBlockType,
        start: int,
        end: int,
        metadata: dict[str, Any],
        *,
        heading_level: int | None = None,
        heading_title: str | None = None,
    ) -> None:
        nonlocal pending_empty_sibling_heading, active_sibling_context_headings
        block_index = len(blocks)
        block_id = _make_block_id(block_index, start, end)
        block_text = source_text[start:end]
        enriched_meta = _enrich_block_metadata(block_type, block_text, start, metadata)

        if block_type == "heading":
            assert heading_level is not None and heading_title is not None
            if (
                pending_empty_sibling_heading is not None
                and pending_empty_sibling_heading[0] == heading_level
                and pending_empty_sibling_heading[1] != heading_title
            ):
                active_sibling_context_headings = [pending_empty_sibling_heading[1]]
                enriched_meta["preceding_empty_sibling_heading"] = pending_empty_sibling_heading[1]
            else:
                active_sibling_context_headings = []
            pending_empty_sibling_heading = (heading_level, heading_title)
            while heading_stack and heading_stack[-1].level >= heading_level:
                heading_stack.pop()
            parent_block_id = heading_stack[-1].block_id if heading_stack else None
            heading_stack.append(
                _HeadingEntry(level=heading_level, title=heading_title, block_id=block_id)
            )
            heading_path = [entry.title for entry in heading_stack]
        else:
            pending_empty_sibling_heading = None
            parent_block_id = heading_stack[-1].block_id if heading_stack else None
            heading_path = [entry.title for entry in heading_stack]
            if active_sibling_context_headings:
                enriched_meta["preceding_empty_sibling_headings"] = list(
                    active_sibling_context_headings
                )

        blocks.append(
            LosslessBlock(
                block_id=block_id,
                block_index=block_index,
                block_type=block_type,
                heading_path=heading_path,
                parent_block_id=parent_block_id,
                start=start,
                end=end,
                text=block_text,
                metadata=enriched_meta,
            )
        )

    idx = 0
    num_lines = len(lines)
    while idx < num_lines:
        content = lines[idx].content
        if not content.strip():
            idx += 1
            continue

        # 1. Fenced code block (``` or ~~~)
        fence = _parse_fence_open(content)
        if fence is not None:
            fence_char, fence_len, info_string, language = fence
            start_offset = lines[idx].start
            j = idx + 1
            closed = False
            while j < num_lines:
                if _is_fence_close(lines[j].content, fence_char, fence_len):
                    closed = True
                    end_offset = lines[j].content_end
                    j += 1
                    break
                j += 1
            if not closed:
                last_non_empty = idx
                for k in range(num_lines - 1, idx, -1):
                    if lines[k].content != "":
                        last_non_empty = k
                        break
                end_offset = lines[last_non_empty].content_end
                j = num_lines

            _emit_block(
                "code",
                start_offset,
                end_offset,
                {
                    "fence": fence_char * fence_len,
                    "language": language,
                    "info_string": info_string,
                    "closed": closed,
                },
            )
            idx = j
            continue

        # 2. ATX heading (# ... ######)
        atx = _parse_atx_heading(content)
        if atx is not None:
            level, title = atx
            _emit_block(
                "heading",
                lines[idx].start,
                lines[idx].content_end,
                {"style": "atx", "level": level, "title": title},
                heading_level=level,
                heading_title=title,
            )
            idx += 1
            continue

        # 3. Markdown pipe table (header + delimiter + body rows)
        if _is_table_start(lines, idx):
            header_line = lines[idx].content
            delim_line = lines[idx + 1].content
            columns = _split_pipe_cells(header_line)
            j = idx + 2
            while j < num_lines:
                row_content = lines[j].content
                if (
                    not row_content.strip()
                    or "|" not in row_content
                    or _parse_fence_open(row_content) is not None
                    or _parse_atx_heading(row_content) is not None
                    or _BLOCKQUOTE_RE.match(row_content)
                ):
                    break
                j += 1

            _emit_block(
                "table",
                lines[idx].start,
                lines[j - 1].content_end,
                {
                    "header_lines": [header_line],
                    "delimiter_line": delim_line,
                    "columns": columns,
                    "row_count": j - (idx + 2),
                },
            )
            idx = j
            continue

        # 4. Thematic break (---, ***, ___) -> unknown/non-prose plain block
        if _THEMATIC_BREAK_RE.match(content):
            _emit_block(
                "plain",
                lines[idx].start,
                lines[idx].content_end,
                {"syntax": "thematic_break"},
            )
            idx += 1
            continue

        # 5. Blockquote (> ...) -> mapped to plain (DB constraint compatible)
        if _BLOCKQUOTE_RE.match(content):
            j = idx + 1
            while j < num_lines and _BLOCKQUOTE_RE.match(lines[j].content):
                j += 1
            _emit_block(
                "plain",
                lines[idx].start,
                lines[j - 1].content_end,
                {"syntax": "blockquote", "line_count": j - idx},
            )
            idx = j
            continue

        # 6. Bullet / numbered list (contiguous items + indented continuations)
        list_start = _parse_list_marker(content)
        if list_start is not None:
            ordered, base_indent = list_start
            item_count = 1
            j = idx + 1
            while j < num_lines:
                next_content = lines[j].content
                if not next_content.strip():
                    break
                if (
                    _parse_fence_open(next_content) is not None
                    or _parse_atx_heading(next_content) is not None
                    or _THEMATIC_BREAK_RE.match(next_content)
                    or _BLOCKQUOTE_RE.match(next_content)
                    or _is_table_start(lines, j)
                ):
                    break
                if _parse_list_marker(next_content) is not None:
                    item_count += 1
                    j += 1
                    continue
                if next_content[0] in (" ", "\t"):
                    j += 1
                    continue
                break

            _emit_block(
                "list",
                lines[idx].start,
                lines[j - 1].content_end,
                {
                    "ordered": ordered,
                    "indent": base_indent,
                    "item_count": item_count,
                },
            )
            idx = j
            continue

        # 7. Setext heading (title line followed by === or ---)
        if idx + 1 < num_lines:
            setext_match = _SETEXT_UNDERLINE_RE.match(lines[idx + 1].content)
            stripped_title = content.strip()
            if (
                setext_match is not None
                and stripped_title
                and not stripped_title.startswith(("-", "*", "+", ">", "`", "#"))
            ):
                level = 1 if setext_match.group(1)[0] == "=" else 2
                _emit_block(
                    "heading",
                    lines[idx].start,
                    lines[idx + 1].content_end,
                    {"style": "setext", "level": level, "title": stripped_title},
                    heading_level=level,
                    heading_title=stripped_title,
                )
                idx += 2
                continue

        # 8. Paragraph (blank-line / structural-boundary separated prose)
        j = idx + 1
        while j < num_lines and not _is_special_block_start(lines, j):
            j += 1

        _emit_block(
            "paragraph",
            lines[idx].start,
            lines[j - 1].content_end,
            {"line_count": j - idx},
        )
        idx = j

    # Plain-text fallback for .txt documents without Markdown structure
    ext = file_extension.lower().lstrip(".") if file_extension else None
    if ext == "txt" and not any(
        b.block_type in _STRUCTURAL_MARKDOWN_TYPES or b.block_type == "plain"
        for b in blocks
    ):
        blocks = [
            block.model_copy(
                update={
                    "block_type": "plain",
                    "metadata": {**block.metadata, "syntax": "plain_text"},
                }
            )
            for block in blocks
        ]

    return LosslessParsedDocument(
        source_text=source_text,
        blocks=tuple(blocks),
        source_sha256=source_sha256,
        document_title=document_title,
        file_extension=file_extension,
    )


__all__ = [
    "VALID_LOSSLESS_BLOCK_TYPES",
    "LosslessBlock",
    "LosslessBlockType",
    "LosslessParsedDocument",
    "parse_lossless_blocks",
]
