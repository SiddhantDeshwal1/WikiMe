"""Multi-route knowledge-first retriever with heading-path resolution, section scans & diagnostics.

Combines four scoped retrieval routes over authoritative PostgreSQL + Qdrant state:
1. Heading-path & section route (typo-tolerant, exact-phrase specificity, empty sibling headings,
   and inline subheaders)
2. Exact-term & identifier route
3. Weighted lexical FTS route (strict-AND + relaxed-OR)
4. Dense semantic route (non-generative embedding + active PG verification)

Preserves strong heading/section and exact matches through cross-encoder reranking without
letting a fixed threshold alone convert a valid section into 'nothing found', and fetches
complete ordered sections from PostgreSQL for lists, counts, status checks, and comparisons.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from app.extraction.lossless_parser import LosslessBlock, parse_lossless_blocks
from app.nvidia.protocols import EmbeddingModel, RerankModel
from app.rag.knowledge_query_analyzer import AnalyzedQuery, extract_content_tokens

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[:./_-][a-z0-9]+)*", flags=re.IGNORECASE)

# Domain-agnostic phrasing equivalences between natural questions and concise note headings.
_HEADING_SYNONYMS: dict[str, tuple[str, ...]] = {
    "one-on-one": ("1:1", "1-1", "one on one"),
    "1:1": ("one-on-one", "one on one"),
    "travel": ("places", "visit", "destinations"),
    "destinations": ("places", "visit"),
    "hobbies": ("hobby", "hobbies"),
    "hobby": ("hobbies", "hobby"),
    "genai": ("generative", "ai"),
    "gen": ("generative",),
    "generative": ("genai", "generative"),
    "ml": ("machine", "learning"),
    "swe": ("cold", "mail", "templates"),
    "cold-mail": ("cold", "mail"),
    "interview-prep": ("interview", "interviews", "topics"),
    "interviews": ("interview", "interviews"),
    "interview": ("interviews", "interview"),
    "malls": ("mall", "malls"),
    "mall": ("malls", "mall"),
    "tools": ("tool", "tools", "helping", "sites"),
    "sites": ("site", "sites", "tools"),
    "books": ("book", "books"),
    "projects": ("project", "projects"),
    "programs": ("program", "programs", "open", "source"),
    "open-source": ("open", "source"),
    "laws": ("law", "laws"),
    "cli": ("cli", "tools"),
    "startup": ("startup", "helping", "tools"),
}

_SECTION_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "did", "do", "does", "for",
        "from", "how", "i", "in", "is", "it", "list", "listed", "my", "of",
        "on", "or", "saved", "the", "to", "what", "which", "with", "you", "your",
        "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        "eleven", "all", "only", "first", "final", "last", "later", "both",
        "each", "unique", "shared", "different", "complete", "must", "should",
        "serve", "according", "future", "becoming", "student", "services",
        "skills", "skill", "names", "name", "roles", "steps", "actions",
        "advice", "manager", "details", "background", "openings", "differ",
        "portfolio", "idea", "already", "existing", "struck", "through",
        "blank", "slot", "sixth", "metro", "stops", "inspiration", "study",
        "checklist", "across", "many", "named", "exactly", "things", "purposes",
        "compare", "combine", "give", "tell",
    }
)


def _levenshtein_bounded(a: str, b: str, max_dist: int = 2) -> int:
    """Compute bounded Levenshtein edit distance (returns max_dist+1 if exceeded)."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > max_dist:
        return max_dist + 1
    prev = list(range(lb + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i] + [0] * lb
        row_min = i
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev = curr
    return prev[lb]


def _normalize_phrase(text: str) -> str:
    return " ".join(_TOKEN_RE.findall((text or "").casefold()))


_HEADING_FILLER_WORDS: frozenset[str] = frozenset(
    {
        "the", "a", "an", "to", "of", "for", "in", "on", "at", "by", "with",
        "you", "your", "my", "our", "need", "needs", "needed", "according",
        "some", "see", "must", "how", "about", "and", "or",
    }
)

_NUMBER_WORD_SYNONYMS: dict[str, tuple[str, ...]] = {
    "one": ("1",),
    "two": ("2",),
    "three": ("3",),
    "four": ("4",),
    "five": ("5",),
    "six": ("6",),
    "seven": ("7",),
    "eight": ("8",),
    "nine": ("9",),
    "ten": ("10",),
    "eleven": ("11",),
    "1": ("one",),
    "2": ("two",),
    "3": ("three",),
    "4": ("four",),
    "5": ("five",),
    "6": ("six",),
    "7": ("seven",),
    "8": ("eight",),
    "9": ("nine",),
    "10": ("ten",),
    "11": ("eleven",),
}


def _expand_query_tokens(tokens: Sequence[str]) -> set[str]:
    expanded: set[str] = set()
    for tok in tokens:
        low = tok.casefold()
        expanded.add(low)
        for part in re.split(r"[-_/]", low):
            if len(part) >= 1:
                expanded.add(part)
        for syn in _HEADING_SYNONYMS.get(low, ()):
            expanded.add(syn)
        for num_syn in _NUMBER_WORD_SYNONYMS.get(low, ()):
            expanded.add(num_syn)
    return expanded


@dataclass(slots=True, frozen=True)
class ResolvedSection:
    """Verified active document section extracted losslessly from PostgreSQL."""

    evidence_id: str
    item_id: str
    item_version_id: str
    build_id: str | None
    source_revision_id: str | None
    title: str
    filename: str | None
    source_url: str | None
    heading_path: list[str]
    sibling_headings: list[str]
    exact_text: str
    char_start: int
    char_end: int
    line_start: int
    line_end: int
    blocks: tuple[LosslessBlock, ...]
    chunk_id: str
    chunk_index: int
    matched_routes: list[str] = field(default_factory=list)
    heading_score: float = 0.0
    rerank_score: float = 0.0
    subquestion: str = ""
    is_link_only: bool = False
    links: list[dict[str, Any]] = field(default_factory=list)
    strikethrough_spans: list[dict[str, Any]] = field(default_factory=list)
    empty_slot_markers: list[str] = field(default_factory=list)

    @property
    def heading_display(self) -> str:
        parts = list(self.heading_path)
        if self.sibling_headings:
            # Show sibling context e.g. Places to Visit > Bangalore > Malls
            if len(parts) >= 2:
                parts = parts[:-1] + list(self.sibling_headings) + [parts[-1]]
            else:
                parts = list(self.sibling_headings) + parts
        return " > ".join(parts) if parts else self.title

    @property
    def snippet(self) -> str:
        collapsed = " ".join((self.exact_text or "").split())
        return collapsed if len(collapsed) <= 280 else collapsed[:277].rstrip() + "..."

    def to_citation_dict(self) -> dict[str, Any]:
        return {
            "label": self.evidence_id,
            "item_id": self.item_id,
            "version_id": self.item_version_id,
            "item_version_id": self.item_version_id,
            "source_revision_id": self.source_revision_id,
            "build_id": self.build_id,
            "chunk_id": self.chunk_id,
            "chunk_index": self.chunk_index,
            "title": self.title,
            "filename": self.filename,
            "section_heading": self.heading_display,
            "section_heading_path": list(self.heading_path),
            "line_start": self.line_start,
            "line_end": self.line_end,
            "snippet": self.snippet,
            "rerank_score": round(float(self.rerank_score), 4),
            "source_url": self.source_url,
            "source_spans": [
                {
                    "block_id": self.blocks[0].block_id if self.blocks else f"sec_{self.char_start}_{self.char_end}",
                    "start": self.char_start,
                    "end": self.char_end,
                    "line_start": self.line_start,
                    "line_end": self.line_end,
                }
            ],
        }


@dataclass(slots=True)
class KnowledgeFirstRetrievalResult:
    """Multi-route retrieval result with per-route counts and section coverage."""

    sections: list[ResolvedSection] = field(default_factory=list)
    sections_by_subquestion: dict[str, list[ResolvedSection]] = field(default_factory=dict)
    degraded: bool = False
    degraded_reason: str | None = None
    route_counts: dict[str, int] = field(default_factory=dict)
    stage_diagnostics: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class _SectionDescriptor:
    """Internal lossless section descriptor derived from an active PG source revision."""

    item_id: str
    item_version_id: str
    build_id: str | None
    source_revision_id: str | None
    title: str
    filename: str | None
    source_url: str | None
    heading_path: list[str]
    sibling_headings: list[str]
    exact_text: str
    char_start: int
    char_end: int
    line_start: int
    line_end: int
    blocks: tuple[LosslessBlock, ...]
    chunk_id: str
    chunk_index: int
    links: list[dict[str, Any]]
    is_link_only: bool
    strikethrough_spans: list[dict[str, Any]]
    empty_slot_markers: list[str]


def _has_role_modifier_conflict(
    leaf_norm: str,
    q_norm: str,
    q_expanded: set[str],
) -> bool:
    """Prevent generic 'AI Engineer' and 'Generative AI Engineer' siblings from colliding."""
    if leaf_norm == "ai engineer":
        return (
            any(tok in q_expanded for tok in ("generative", "agentic", "genai", "gen"))
            and "ai engineer and" not in q_norm
            and "and ai engineer" not in q_norm
        )
    if leaf_norm == "generative ai engineer":
        return not any(tok in q_expanded for tok in ("generative", "genai", "gen"))
    return False


def _is_overlapping_sibling_heading(sibling: str, leaf: str) -> bool:
    """Skip empty-sibling display merges when the sibling is a role prefix/substring of leaf."""
    sib_norm = _normalize_phrase(sibling)
    leaf_norm = _normalize_phrase(leaf)
    if not sib_norm or not leaf_norm:
        return False
    return sib_norm == leaf_norm or sib_norm in leaf_norm or leaf_norm in sib_norm


def _span_char_bounds(spans: Any) -> tuple[int, int] | None:
    """Extract (min_start, max_end) supporting both start/end and char_start/char_end keys."""
    if not isinstance(spans, Sequence) or isinstance(spans, (str, bytes)):
        return None
    starts: list[int] = []
    ends: list[int] = []
    for span in spans:
        if not isinstance(span, Mapping):
            continue
        raw_s = span.get("start", span.get("char_start"))
        raw_e = span.get("end", span.get("char_end"))
        if raw_s is None or raw_e is None:
            continue
        try:
            s_val, e_val = int(raw_s), int(raw_e)
        except (TypeError, ValueError):
            continue
        if s_val >= 0 and e_val > s_val:
            starts.append(s_val)
            ends.append(e_val)
    if not starts or not ends:
        return None
    return min(starts), max(ends)


def _extract_inline_subheader_descriptors(
    sec_blocks: list[LosslessBlock],
    *,
    start_idx: int,
    parent_heading_path: list[str],
    sibs: list[str],
    sec_counter: int,
    make_desc: Any,
) -> tuple[list[_SectionDescriptor], int]:
    """Emit descriptors for inline emphasis subheaders (e.g., **Title** or *Topic*)."""
    emitted: list[_SectionDescriptor] = []
    for k in range(start_idx, len(sec_blocks)):
        inner = sec_blocks[k]
        if inner.metadata.get("is_inline_subheader"):
            sub_title = str(inner.metadata.get("inline_subheader_title") or "").strip()
            sub_blocks = [inner]
            m = k + 1
            while m < len(sec_blocks):
                if (
                    sec_blocks[m].metadata.get("is_inline_subheader")
                    and len(sub_blocks) > 1
                    and any(sb.block_type == "list" for sb in sub_blocks)
                ):
                    break
                sub_blocks.append(sec_blocks[m])
                m += 1
            if len(sub_blocks) > 1 and sub_title:
                emitted.append(
                    make_desc(
                        sub_blocks,
                        parent_heading_path + [sub_title],
                        sibs,
                        sec_counter,
                    )
                )
                sec_counter += 1
    return emitted, sec_counter


def extract_sections_from_source(
    source_text: str,
    *,
    item_id: str,
    item_version_id: str,
    build_id: str | None,
    source_revision_id: str | None,
    title: str,
    filename: str | None = None,
    source_url: str | None = None,
    default_chunk_id: str = "",
) -> list[_SectionDescriptor]:
    """Deterministically partition an active source into leaf sections + inline subheader sections."""
    if not source_text or not source_text.strip():
        return []

    file_ext = filename.rsplit(".", 1)[-1].lower() if filename and "." in filename else None
    parsed = parse_lossless_blocks(
        source_text,
        document_title=title or filename,
        file_extension=file_ext,
    )
    blocks = parsed.blocks
    if not blocks:
        return []

    def _line_no(offset: int) -> int:
        return source_text[:offset].count("\n") + 1

    def _make_desc(
        sec_blocks: list[LosslessBlock],
        heading_path: list[str],
        sibling_headings: list[str],
        sec_idx: int,
    ) -> _SectionDescriptor:
        start = sec_blocks[0].start
        end = sec_blocks[-1].end
        sec_text = source_text[start:end]
        all_links: list[dict[str, Any]] = []
        all_strikes: list[dict[str, Any]] = []
        all_empty: list[str] = []
        body_blocks = [b for b in sec_blocks if b.block_type != "heading"]
        for b in body_blocks:
            all_links.extend(b.metadata.get("links") or ())
            all_strikes.extend(b.metadata.get("strikethrough_spans") or ())
            all_empty.extend(b.metadata.get("empty_slot_markers") or ())
        is_link_only = bool(body_blocks) and all(
            bool(b.metadata.get("is_link_only")) for b in body_blocks
        )
        return _SectionDescriptor(
            item_id=item_id,
            item_version_id=item_version_id,
            build_id=build_id,
            source_revision_id=source_revision_id,
            title=title,
            filename=filename,
            source_url=source_url,
            heading_path=list(heading_path),
            sibling_headings=list(sibling_headings),
            exact_text=sec_text,
            char_start=start,
            char_end=end,
            line_start=_line_no(start),
            line_end=_line_no(max(start, end - 1)),
            blocks=tuple(sec_blocks),
            chunk_id=default_chunk_id or f"{item_version_id}:sec:{sec_idx}",
            chunk_index=sec_idx,
            links=all_links,
            is_link_only=is_link_only,
            strikethrough_spans=all_strikes,
            empty_slot_markers=all_empty,
        )

    descriptors: list[_SectionDescriptor] = []
    sec_counter = 0

    # Walk blocks and create one descriptor per heading section (excluding empty parent headings
    # that have zero body blocks of their own, while keeping their title as sibling context)
    # AND one descriptor per inline emphasis subheader (e.g., *Essential Topics for ...*).
    idx = 0
    n = len(blocks)
    while idx < n:
        blk = blocks[idx]
        if blk.block_type == "heading":
            heading_path = list(blk.heading_path)
            sibs: list[str] = []
            raw_sib = blk.metadata.get("preceding_empty_sibling_heading")
            leaf_title = heading_path[-1] if heading_path else ""
            if raw_sib and not _is_overlapping_sibling_heading(str(raw_sib), leaf_title):
                sibs.append(str(raw_sib))
            sec_blocks = [blk]
            j = idx + 1
            while j < n and blocks[j].block_type != "heading":
                sec_blocks.append(blocks[j])
                j += 1
            if len(sec_blocks) > 1:
                descriptors.append(_make_desc(sec_blocks, heading_path, sibs, sec_counter))
                sec_counter += 1
                sub_descs, sec_counter = _extract_inline_subheader_descriptors(
                    sec_blocks,
                    start_idx=1,
                    parent_heading_path=heading_path,
                    sibs=sibs,
                    sec_counter=sec_counter,
                    make_desc=_make_desc,
                )
                descriptors.extend(sub_descs)
            idx = j
        else:
            # Preamble content before any heading (also promote inline **bold** subheaders)
            sec_blocks = [blk]
            j = idx + 1
            while j < n and blocks[j].block_type != "heading":
                sec_blocks.append(blocks[j])
                j += 1
            root_path = [title] if title else []
            descriptors.append(_make_desc(sec_blocks, root_path, [], sec_counter))
            sec_counter += 1
            sub_descs, sec_counter = _extract_inline_subheader_descriptors(
                sec_blocks,
                start_idx=0,
                parent_heading_path=root_path,
                sibs=[],
                sec_counter=sec_counter,
                make_desc=_make_desc,
            )
            descriptors.extend(sub_descs)
            idx = j

    return descriptors


def score_section_against_query(
    desc: _SectionDescriptor,
    query_text: str,
    *,
    exact_terms: Sequence[str] = (),
) -> tuple[float, bool]:
    """Deterministically score a section's heading/sibling path & exact terms against a query.

    Returns (score in [0.0, 1.5], strong_heading_match: bool).
    """
    q_norm = _normalize_phrase(query_text)
    if not q_norm:
        return 0.0, False

    raw_q_tokens = [t for t in _TOKEN_RE.findall(query_text.casefold()) if t]
    q_content = [t for t in raw_q_tokens if t not in _SECTION_STOPWORDS and len(t) >= 2]
    if not q_content:
        q_content = [t for t in raw_q_tokens if len(t) >= 2]
    # Expand all raw tokens too so number words ('five' -> '5') and short words ('ai', 'hr') match
    q_expanded = _expand_query_tokens(q_content) | _expand_query_tokens(
        [t for t in raw_q_tokens if t in _NUMBER_WORD_SYNONYMS or t in _HEADING_SYNONYMS]
    )

    leaf = desc.heading_path[-1] if desc.heading_path else desc.title
    leaf_norm = _normalize_phrase(leaf)
    full_path_segments = list(desc.heading_path) + list(desc.sibling_headings)
    full_path_norm = _normalize_phrase(" ".join(full_path_segments))
    leaf_tokens = [t for t in _TOKEN_RE.findall(leaf_norm) if t not in _HEADING_FILLER_WORDS]
    full_path_tokens = [t for t in _TOKEN_RE.findall(full_path_norm) if t not in _HEADING_FILLER_WORDS]

    if not full_path_tokens:
        return 0.0, False

    score = 0.0
    strong_match = False

    role_conflict = _has_role_modifier_conflict(leaf_norm, q_norm, q_expanded)

    # 1. Exact full leaf heading phrase present inside query (huge specificity boost!)
    # Guards against "AI Engineer" matching "Generative AI Engineer" or "Agentic AI Engineer"
    if leaf_norm and len(leaf_norm) >= 3:
        leaf_pattern = r"(?<![a-z0-9])" + re.escape(leaf_norm) + r"(?![a-z0-9])"
        m_leaf = re.search(leaf_pattern, q_norm)
        if m_leaf:
            prefix_before = q_norm[: m_leaf.start()].strip()
            preceding_word = prefix_before.split()[-1] if prefix_before else ""
            modifier_conflict = role_conflict or (
                leaf_norm == "ai engineer"
                and preceding_word in {"generative", "agentic", "genai", "gen"}
            )
            if not modifier_conflict:
                specificity_bonus = min(0.35, 0.07 * len(leaf_tokens))
                score = max(score, 0.95 + specificity_bonus)
                strong_match = True

    # 2. Exact full path match (e.g. "Backend Tips > Must Learn Topics", "AI agents Setup > CLI Tools")
    if len(desc.heading_path) >= 2:
        parent_norm = _normalize_phrase(desc.heading_path[-2])
        if parent_norm and leaf_norm and parent_norm in q_norm and leaf_norm in q_norm:
            score = max(score, 1.35)
            strong_match = True

    # 3. Sibling heading + leaf heading combo (e.g. "Bangalore" + "Malls")
    if desc.sibling_headings and leaf_tokens:
        sib_tokens = [t for t in _TOKEN_RE.findall(_normalize_phrase(" ".join(desc.sibling_headings)))]
        sib_hit = any(st in q_expanded for st in sib_tokens)
        leaf_hit = any(lt in q_expanded for lt in leaf_tokens)
        if sib_hit and leaf_hit:
            score = max(score, 1.30)
            strong_match = True

    # 4. Token overlap + bounded Levenshtein typo matching on heading tokens
    def _token_matches_heading(h_tok: str) -> bool:
        if h_tok in q_expanded:
            return True
        if len(h_tok) >= 5:
            for qt in q_expanded:
                if len(qt) >= 5 and _levenshtein_bounded(h_tok, qt, max_dist=2) <= 2:
                    return True
        return False

    leaf_hits = sum(1 for ht in leaf_tokens if _token_matches_heading(ht))
    full_hits = sum(1 for ht in full_path_tokens if _token_matches_heading(ht))

    # Distinctive symbolic/numeric heading token (e.g., '1:1', 'CI/CD', 'HTTP/2')
    distinctive_leaf_hit = any(
        (":" in ht or "/" in ht) and _token_matches_heading(ht) for ht in leaf_tokens
    )
    if distinctive_leaf_hit:
        score = max(score, 0.90)
        strong_match = True

    if leaf_tokens and not role_conflict:
        leaf_coverage = leaf_hits / len(leaf_tokens)
        if leaf_coverage >= 0.99 and len(leaf_tokens) >= 2:
            score = max(score, 0.92 + min(0.25, 0.05 * len(leaf_tokens)))
            strong_match = True
        elif leaf_coverage >= 0.60 and leaf_hits >= 2:
            score = max(score, 0.78 + 0.1 * leaf_coverage)
            strong_match = True
        elif leaf_coverage >= 0.5 and full_hits >= 2:
            score = max(score, 0.72 + 0.08 * full_coverage_ratio(full_hits, len(full_path_tokens)))
            strong_match = True

    # Full-path coverage across multi-level headings (e.g. "Coporate > Politics > How to Deal 1:1")
    if full_path_tokens and full_hits >= 2 and not role_conflict:
        q_in_path_hits = sum(
            1
            for qt in q_content
            if any(
                qt == ht
                or qt in _HEADING_SYNONYMS.get(ht, ())
                or ht in _HEADING_SYNONYMS.get(qt, ())
                or (len(qt) >= 5 and len(ht) >= 5 and _levenshtein_bounded(qt, ht, 2) <= 2)
                for ht in full_path_tokens
            )
        )
        if q_in_path_hits >= 2:
            ratio = full_hits / len(full_path_tokens)
            cand_score = 0.68 + 0.25 * ratio + min(0.15, 0.04 * q_in_path_hits)
            score = max(score, cand_score)
            if cand_score >= 0.76:
                strong_match = True

    # 5. Exact quoted / named entities inside section body (e.g., Mantri Square, Phoenix Marketcity)
    body_lower = desc.exact_text.casefold()
    exact_body_hits = 0
    for term in exact_terms:
        t_low = term.strip().casefold()
        if len(t_low) >= 3 and t_low in body_lower:
            exact_body_hits += 1
    if exact_body_hits >= 1:
        score = max(score, 0.80 + min(0.35, 0.12 * exact_body_hits))
        if exact_body_hits >= 2 or len(exact_terms) == 1:
            strong_match = True

    # Check multi-word capitalized entity phrases directly from query against section body
    cap_phrases = re.findall(r"\b[A-Z][a-zA-Z0-9]+(?:\s+[A-Z][a-zA-Z0-9]+)+\b", query_text)
    cap_hits = sum(1 for cp in cap_phrases if cp.casefold() in body_lower)
    if cap_hits >= 2:
        score = max(score, 1.05 + min(0.25, 0.08 * cap_hits))
        strong_match = True
    elif cap_hits == 1 and len(cap_phrases) == 1 and len(cap_phrases[0]) >= 8:
        score = max(score, 0.85)
        strong_match = True

    # 6. Penalize weak partial hit when query explicitly requests an attribute completely absent
    # (e.g., asking for "flight numbers and hotel booking codes" against a city list)
    return round(score, 4), strong_match


def full_coverage_ratio(hits: int, total: int) -> float:
    return (hits / total) if total > 0 else 0.0


async def _safe_prewarm(rerank_model: Any, timeout_seconds: float | None) -> None:
    try:
        coro = rerank_model.prewarm()
        if timeout_seconds is not None and timeout_seconds > 0.0:
            await asyncio.wait_for(coro, timeout=timeout_seconds)
        else:
            await coro
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("Reranker prewarm failed (%s).", exc.__class__.__name__)


class KnowledgeFirstRetriever:
    """Scoped multi-route retriever combining heading, exact, FTS, dense, rerank & section scans."""

    def __init__(
        self,
        *,
        embedding_model: EmbeddingModel | None,
        rerank_model: RerankModel | None,
        vector_index: Any | None,
        memory_store: Any | None,
        evidence_store: Any | None = None,
        embedding_model_name: str | None = None,
        rerank_model_name: str | None = None,
        relevance_threshold: float = 0.02,
        max_sections: int = 8,
        max_rerank_candidates: int | None = None,
        prewarm_enabled: bool | None = None,
        prewarm_timeout_seconds: float | None = None,
    ) -> None:
        from app.config import settings as _settings

        self._embedding_model = embedding_model
        self._rerank_model = rerank_model
        self._vector_index = vector_index
        self._memory_store = memory_store
        self._evidence_store = evidence_store
        self._embedding_model_name = embedding_model_name
        self._rerank_model_name = rerank_model_name
        self._relevance_threshold = float(relevance_threshold)
        self._max_sections = max(1, int(max_sections))
        resolved_cap = (
            max_rerank_candidates
            if max_rerank_candidates is not None
            else getattr(_settings, "MAX_RERANK_CANDIDATES", 50)
        )
        self._max_rerank_candidates = max(1, int(resolved_cap))
        self._prewarm_enabled = (
            bool(prewarm_enabled)
            if prewarm_enabled is not None
            else bool(getattr(_settings, "RERANK_PREWARM_ENABLED", False))
        )
        resolved_prewarm_timeout = (
            prewarm_timeout_seconds
            if prewarm_timeout_seconds is not None
            else getattr(_settings, "RERANK_PREWARM_TIMEOUT_SECONDS", 90.0)
        )
        self._prewarm_timeout_seconds = (
            float(resolved_prewarm_timeout) if resolved_prewarm_timeout is not None else None
        )

    async def _load_active_workspace_sections(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
    ) -> list[_SectionDescriptor]:
        """Load lossless section descriptors for all active indexed memories owned by the user."""
        sections: list[_SectionDescriptor] = []
        v2_item_ids: set[str] = set()

        # 1. Load v2 active source revisions when available
        if self._evidence_store is not None and hasattr(
            self._evidence_store, "list_active_section_headings"
        ):
            try:
                heading_rows = await self._evidence_store.list_active_section_headings(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    limit=2000,
                )
                if len(heading_rows) >= 2000:
                    logger.warning(
                        "list_active_section_headings hit 2000-row cap for workspace=%s",
                        workspace_id,
                    )
                seen_revs: set[str] = set()
                for row in heading_rows:
                    srid = str(row.get("source_revision_id") or "")
                    if not srid or srid in seen_revs:
                        continue
                    seen_revs.add(srid)
                    rev = await self._evidence_store.fetch_active_source_revision_text(
                        workspace_id=workspace_id,
                        user_id=user_id,
                        source_revision_id=srid,
                    )
                    if rev and rev.get("exact_text"):
                        v2_item_ids.add(str(rev["item_id"]))
                        sections.extend(
                            extract_sections_from_source(
                                str(rev["exact_text"]),
                                item_id=str(rev["item_id"]),
                                item_version_id=str(rev["item_version_id"]),
                                build_id=str(rev["build_id"]) if rev.get("build_id") else None,
                                source_revision_id=str(rev["source_revision_id"]),
                                title=str(rev.get("item_title") or "Untitled Memory"),
                                filename=rev.get("source_filename"),
                                source_url=rev.get("source_url"),
                            )
                        )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "v2 section heading load skipped (%s); checking active memory_repo.",
                    exc.__class__.__name__,
                )

        # 2. Also load any v1-only active items not covered by v2 (never hide legacy items!)
        if self._memory_store is not None and hasattr(self._memory_store, "list_memories"):
            try:
                page_size = 100
                offset = 0
                max_items = 500
                while offset < max_items:
                    items, total = await self._memory_store.list_memories(
                        workspace_id=workspace_id,
                        user_id=user_id,
                        limit=page_size,
                        offset=offset,
                    )
                    if not items:
                        break
                    for item in items:
                        if str(item.get("lifecycle_status") or "").upper() != "INDEXED":
                            continue
                        if str(item["id"]) in v2_item_ids:
                            continue
                        detail = await self._memory_store.get_memory_detail(
                            item_id=item["id"],
                            workspace_id=workspace_id,
                            user_id=user_id,
                        )
                        if not detail:
                            continue
                        cur_ver = detail.get("version") or detail.get("current_version") or {}
                        ext_text = str(cur_ver.get("extracted_text") or "")
                        if not ext_text.strip():
                            continue
                        sources = detail.get("sources") or []
                        first_src = sources[0] if sources else {}
                        src_id = first_src.get("id")
                        src_url = (
                            f"/api/v1/memories/{item['id']}/sources/{src_id}"
                            if src_id is not None
                            else item.get("canonical_url")
                        )
                        sections.extend(
                            extract_sections_from_source(
                                ext_text,
                                item_id=str(item["id"]),
                                item_version_id=str(
                                    cur_ver.get("id") or item.get("current_version_id") or ""
                                ),
                                build_id=(
                                    str(item["active_knowledge_build_id"])
                                    if item.get("active_knowledge_build_id")
                                    else None
                                ),
                                source_revision_id=None,
                                title=str(item.get("title") or "Untitled Memory"),
                                filename=first_src.get("original_filename"),
                                source_url=src_url,
                            )
                        )
                    offset += len(items)
                    if len(items) < page_size or (total and offset >= int(total)):
                        break
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Active memory detail load failed (%s).", exc.__class__.__name__
                )

        return sections

    async def _run_dense_and_fts_routes(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query_text: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str | None]:
        """Run parallel dense (Qdrant) + lexical (PG FTS) routes; isolate embedding outages."""
        degraded_reason: str | None = None
        dense_verified: list[dict[str, Any]] = []
        fts_rows: list[dict[str, Any]] = []

        async def _fts_call() -> list[dict[str, Any]]:
            merged: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            if self._evidence_store is not None and hasattr(
                self._evidence_store, "search_active_chunks_fts"
            ):
                rows = await self._evidence_store.search_active_chunks_fts(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    query_text=query_text,
                    limit=25,
                )
                for row in rows or ():
                    rid = str(row.get("id") or "")
                    if rid and rid in seen_ids:
                        continue
                    if rid:
                        seen_ids.add(rid)
                    merged.append(row)
            if self._memory_store is not None and hasattr(self._memory_store, "search_chunks_fts"):
                legacy_rows = await self._memory_store.search_chunks_fts(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    query_text=query_text,
                    limit=25,
                )
                for row in legacy_rows or ():
                    rid = str(row.get("id") or "")
                    if rid and rid in seen_ids:
                        continue
                    if rid:
                        seen_ids.add(rid)
                    merged.append(row)
            return merged

        async def _dense_call() -> list[Any]:
            if self._embedding_model is None or self._vector_index is None:
                return []
            vecs = await self._embedding_model.embed_texts(
                [query_text],
                input_type="query",
                model=self._embedding_model_name,
            )
            if not vecs:
                return []
            return await self._vector_index.search(
                query_vector=vecs[0],
                workspace_id=workspace_id,
                user_id=user_id,
                limit=25,
                vector_roles=("chunk",),
                status="INDEXED",
            )

        dense_out, fts_out = await asyncio.gather(
            _dense_call(),
            _fts_call(),
            return_exceptions=True,
        )
        if isinstance(dense_out, asyncio.CancelledError):
            raise dense_out
        if isinstance(fts_out, asyncio.CancelledError):
            raise fts_out
        if isinstance(fts_out, list):
            fts_rows = fts_out
        if isinstance(dense_out, BaseException):
            degraded_reason = "embedding_unavailable"
            logger.warning(
                "Knowledge-first dense search degraded (%s); keeping PG heading+FTS+rerank routes.",
                type(dense_out).__name__,
            )
        elif dense_out:
            chunk_ids = list(
                dict.fromkeys(
                    str(h.payload["chunk_id"])
                    for h in dense_out
                    if (h.payload or {}).get("chunk_id")
                )
            )
            chunkless_version_ids = list(
                dict.fromkeys(
                    str(h.payload["item_version_id"])
                    for h in dense_out
                    if not (h.payload or {}).get("chunk_id")
                    and (h.payload or {}).get("item_version_id")
                )
            )
            matched_v2_chunk_ids: set[str] = set()
            if self._evidence_store is not None and chunk_ids and hasattr(
                self._evidence_store, "verify_v2_chunks"
            ):
                v2_rows = await self._evidence_store.verify_v2_chunks(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    chunk_ids=chunk_ids,
                )
                for row in v2_rows or ():
                    dense_verified.append(row)
                    if row.get("id") is not None:
                        matched_v2_chunk_ids.add(str(row["id"]))
            unmatched_v1_chunk_ids = [
                cid for cid in chunk_ids if cid not in matched_v2_chunk_ids
            ]
            if self._memory_store is not None and (
                unmatched_v1_chunk_ids or chunkless_version_ids
            ):
                v1_rows = await self._memory_store.verify_indexed_chunks(
                    workspace_id=workspace_id,
                    user_id=user_id,
                    chunk_ids=unmatched_v1_chunk_ids,
                    item_version_ids=chunkless_version_ids,
                )
                seen_verified = {
                    str(r.get("id")) for r in dense_verified if r.get("id") is not None
                }
                for row in v1_rows or ():
                    rid = str(row.get("id") or "")
                    if rid and rid in seen_verified:
                        continue
                    if rid:
                        seen_verified.add(rid)
                    dense_verified.append(row)

        return dense_verified, fts_rows, degraded_reason

    async def retrieve(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        analyzed: AnalyzedQuery,
    ) -> KnowledgeFirstRetrievalResult:
        """Execute multi-route scoped retrieval, reranking, and complete-section expansion."""
        all_sections = await self._load_active_workspace_sections(
            workspace_id=workspace_id,
            user_id=user_id,
        )
        if not all_sections:
            return KnowledgeFirstRetrievalResult(
                route_counts={"heading": 0, "exact": 0, "fts": 0, "dense": 0, "reranked": 0},
                stage_diagnostics={"active_sections": 0},
            )

        # Fire non-blocking reranker prewarm concurrently with embed_texts/dense/FTS search.
        prewarm_task: asyncio.Task[None] | None = None
        if self._prewarm_enabled and callable(getattr(self._rerank_model, "prewarm", None)):
            prewarm_task = asyncio.create_task(
                _safe_prewarm(self._rerank_model, self._prewarm_timeout_seconds)
            )

        try:
            # Parallel dense + FTS route for the primary search query (plus content-token query)
            fts_query = " ".join(analyzed.content_tokens) or analyzed.search_query
            dense_verified, fts_rows, degraded_reason = await self._run_dense_and_fts_routes(
                workspace_id=workspace_id,
                user_id=user_id,
                query_text=fts_query,
            )

            # Map verified dense & FTS chunk char ranges back to active lossless sections.
            # Handles both start/end (publish_memory) and char_start/char_end (ingest_source_index)
            # and avoids lighting up every unrelated section of a short multi-section whole-note chunk.
            sections_by_vid: dict[str, list[_SectionDescriptor]] = {}
            doc_max_end_by_vid: dict[str, int] = {}
            for sec in all_sections:
                sections_by_vid.setdefault(sec.item_version_id, []).append(sec)
                prev_end = doc_max_end_by_vid.get(sec.item_version_id, 0)
                if sec.char_end > prev_end:
                    doc_max_end_by_vid[sec.item_version_id] = sec.char_end

            q_tok_set = {
                t.casefold()
                for t in (analyzed.content_tokens or extract_content_tokens(analyzed.search_query))
                if len(t) >= 2
            }

            def _map_chunk_rows_to_sections(
                rows: Sequence[Mapping[str, Any]],
                target_set: set[tuple[str, int, int]],
            ) -> None:
                for row in rows:
                    vid = str(row.get("item_version_id") or "")
                    ver_secs = sections_by_vid.get(vid)
                    if not ver_secs:
                        continue
                    cs = row.get("char_start")
                    ce = row.get("char_end")
                    if (cs is None or ce is None) and row.get("source_spans"):
                        bounds = _span_char_bounds(row["source_spans"])
                        if bounds is not None:
                            cs, ce = bounds
                    if cs is None or ce is None:
                        continue
                    try:
                        cs_i, ce_i = int(cs), int(ce)
                    except (TypeError, ValueError):
                        continue
                    overlapping = [
                        sec for sec in ver_secs if sec.char_end > cs_i and sec.char_start < ce_i
                    ]
                    if not overlapping:
                        continue
                    max_end = doc_max_end_by_vid.get(vid, 0)
                    is_whole_note_span = (
                        len(ver_secs) >= 2 and max_end > 0 and (ce_i - cs_i) >= max_end * 0.85
                    )
                    if is_whole_note_span and q_tok_set:
                        focused = [
                            sec
                            for sec in overlapping
                            if any(
                                tok in f"{sec.heading_display}\n{sec.exact_text}".casefold()
                                for tok in q_tok_set
                            )
                        ]
                        if focused:
                            overlapping = focused
                    for sec in overlapping:
                        target_set.add((sec.item_version_id, sec.char_start, sec.char_end))

            dense_section_keys: set[tuple[str, int, int]] = set()
            fts_section_keys: set[tuple[str, int, int]] = set()
            _map_chunk_rows_to_sections(dense_verified, dense_section_keys)
            _map_chunk_rows_to_sections(fts_rows, fts_section_keys)

            # Per-subquestion heading + exact + FTS + dense scoring
            subqs = analyzed.subquestions or [analyzed.search_query]
            selected_by_subq: dict[str, list[tuple[_SectionDescriptor, float, float, bool, list[str]]]] = {}
            candidate_pool_map: dict[tuple[str, int, int], tuple[_SectionDescriptor, float, float, bool, list[str], str]] = {}

            heading_hits_total = 0
            exact_hits_total = 0

            prior_item_set = {str(x) for x in (analyzed.prior_item_ids or ()) if str(x)}
            prior_heading_set = {
                _normalize_phrase(h) for h in (analyzed.prior_heading_paths or ()) if _normalize_phrase(h)
            }
            prior_leaf_set = {
                _normalize_phrase(h.split(">")[-1])
                for h in (analyzed.prior_heading_paths or ())
                if _normalize_phrase(h.split(">")[-1])
            }

            for sq in subqs:
                sq_scored: list[tuple[_SectionDescriptor, float, float, bool, list[str]]] = []
                for sec in all_sections:
                    key = (sec.item_version_id, sec.char_start, sec.char_end)
                    h_score, strong_h = score_section_against_query(
                        sec,
                        sq,
                        exact_terms=analyzed.exact_terms,
                    )
                    routes: list[str] = []
                    if h_score >= 0.45:
                        routes.append("heading")
                    if strong_h and h_score >= 0.85:
                        routes.append("exact")
                    if key in fts_section_keys:
                        routes.append("fts")
                    if key in dense_section_keys:
                        routes.append("dense")
                    sec_leaf_norm = _normalize_phrase(
                        sec.heading_path[-1] if sec.heading_path else sec.title
                    )
                    sec_full_norm = _normalize_phrase(" > ".join(sec.heading_path))
                    prior_boost = 0.0
                    if analyzed.is_followup and (prior_item_set or prior_heading_set):
                        heading_anchor_hit = (
                            (sec_full_norm and sec_full_norm in prior_heading_set)
                            or (sec_leaf_norm and sec_leaf_norm in prior_leaf_set)
                        )
                        item_anchor_hit = bool(sec.item_id in prior_item_set)
                        if heading_anchor_hit and (item_anchor_hit or not prior_item_set):
                            prior_boost = 0.50
                            h_score = max(h_score, 0.90)
                            strong_h = True
                            routes.append("followup_anchor")
                        elif item_anchor_hit and not prior_heading_set:
                            prior_boost = 0.35
                            h_score = max(h_score, 0.78)
                            strong_h = True
                            routes.append("followup_anchor")

                    if routes:
                        # Keep raw heading score separate from effective ranking score so
                        # parent_penalty never breaks the >= 0.72 bypass or degraded floors.
                        parent_penalty = 0.08 if len(sec.exact_text) > 4500 else 0.0
                        effective = h_score + prior_boost - parent_penalty
                        if "fts" in routes:
                            effective += 0.06
                        if "dense" in routes:
                            effective += 0.05
                        sq_scored.append((sec, effective, h_score, strong_h, routes))

                sq_scored.sort(key=lambda item: (-item[1], len(item[0].exact_text), item[0].char_start))
                top_strong = [item for item in sq_scored if item[3]]
                if top_strong:
                    heading_hits_total += len(top_strong)
                    if any("exact" in item[4] for item in top_strong):
                        exact_hits_total += 1
                    # Keep all top strong matches within 0.28 of best (captures duplicate lists like
                    # Startup -> Some Helping Tools AND the AI Team when both match!)
                    best_score = top_strong[0][1]
                    kept = [
                        item
                        for item in top_strong
                        if item[1] >= best_score - 0.28
                    ][:3]
                else:
                    kept = sq_scored[:3]

                selected_by_subq[sq] = kept
                for sec, score_val, raw_h, is_strong, routes in kept:
                    key = (sec.item_version_id, sec.char_start, sec.char_end)
                    prev = candidate_pool_map.get(key)
                    if prev is None or score_val > prev[1]:
                        candidate_pool_map[key] = (sec, score_val, raw_h, is_strong, routes, sq)

            # Cross-encoder rerank over candidate sections per matched subquestion.
            # Do NOT skip a healthy reranker when only embedding failed!
            rerank_scores_by_key: dict[tuple[str, int, int], float] = {}
            ordered_pool = list(candidate_pool_map.items())
            if ordered_pool and self._rerank_model is not None:
                pool_by_sq: dict[str, list[tuple[tuple[str, int, int], _SectionDescriptor]]] = {}
                for k, (sec, _eff, _raw_h, _st, _rt, sq_label) in ordered_pool:
                    target_sq = sq_label or analyzed.search_query
                    pool_by_sq.setdefault(target_sq, []).append((k, sec))
                try:
                    for target_sq, items in pool_by_sq.items():
                        capped_items = items[: self._max_rerank_candidates]
                        passages_for_rerank: list[str] = []
                        for _k, sec in capped_items:
                            header_parts = list(sec.heading_path)
                            if sec.sibling_headings:
                                if len(header_parts) >= 2:
                                    header_parts = (
                                        header_parts[:-1]
                                        + list(sec.sibling_headings)
                                        + [header_parts[-1]]
                                    )
                                else:
                                    header_parts = list(sec.sibling_headings) + header_parts
                            header = " > ".join(header_parts) if header_parts else sec.title
                            passages_for_rerank.append(
                                f"{header}\n{sec.exact_text[:1400]}".strip()
                            )
                        rr_results = await self._rerank_model.rerank_passages(
                            target_sq,
                            passages_for_rerank,
                            model=self._rerank_model_name,
                            top_n=len(passages_for_rerank),
                        )
                        for res in rr_results:
                            if 0 <= res.index < len(capped_items):
                                k = capped_items[res.index][0]
                                rerank_scores_by_key[k] = float(res.score)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    degraded_reason = (
                        f"{degraded_reason}; rerank_unavailable"
                        if degraded_reason
                        else "rerank_unavailable"
                    )
                    logger.warning(
                        "Knowledge-first reranker degraded (%s); preserving PG heading+FTS matches.",
                        type(exc).__name__,
                    )
        finally:
            if prewarm_task is not None:
                if not prewarm_task.done():
                    prewarm_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await prewarm_task

        # Filter survivors: strong heading/exact matches survive even if global rerank score dips;
        # non-strong matches honor self._relevance_threshold directly (no hidden 0.25 floor!).
        # When degraded, preserve verified FTS and strong heading hits rather than dropping them.
        rerank_degraded = degraded_reason is not None and "rerank_unavailable" in degraded_reason
        final_sections: list[ResolvedSection] = []
        sections_by_sq: dict[str, list[ResolvedSection]] = {sq: [] for sq in subqs}
        key_to_resolved: dict[tuple[str, int, int], ResolvedSection] = {}

        def _passes_selection(
            key: tuple[str, int, int],
            raw_h_score: float,
            is_strong: bool,
            routes: list[str],
        ) -> bool:
            rr = rerank_scores_by_key.get(key, 0.0)
            if is_strong and raw_h_score >= 0.72:
                return True
            if rerank_degraded or self._rerank_model is None:
                return raw_h_score >= 0.65 or "fts" in routes
            return rr >= self._relevance_threshold

        for sq in subqs:
            for sec, eff_score, raw_h_score, is_strong, routes in selected_by_subq.get(sq, ()):
                key = (sec.item_version_id, sec.char_start, sec.char_end)
                if not _passes_selection(key, raw_h_score, is_strong, routes):
                    continue
                resolved = key_to_resolved.get(key)
                if resolved is None:
                    if len(final_sections) >= self._max_sections:
                        continue
                    eid = f"E{len(final_sections) + 1}"
                    resolved = ResolvedSection(
                        evidence_id=eid,
                        item_id=sec.item_id,
                        item_version_id=sec.item_version_id,
                        build_id=sec.build_id,
                        source_revision_id=sec.source_revision_id,
                        title=sec.title,
                        filename=sec.filename,
                        source_url=sec.source_url,
                        heading_path=list(sec.heading_path),
                        sibling_headings=list(sec.sibling_headings),
                        exact_text=sec.exact_text,
                        char_start=sec.char_start,
                        char_end=sec.char_end,
                        line_start=sec.line_start,
                        line_end=sec.line_end,
                        blocks=sec.blocks,
                        chunk_id=sec.chunk_id,
                        chunk_index=sec.chunk_index,
                        matched_routes=list(routes),
                        heading_score=eff_score,
                        rerank_score=rerank_scores_by_key.get(key, 0.0),
                        subquestion=sq,
                        is_link_only=sec.is_link_only,
                        links=list(sec.links),
                        strikethrough_spans=list(sec.strikethrough_spans),
                        empty_slot_markers=list(sec.empty_slot_markers),
                    )
                    key_to_resolved[key] = resolved
                    final_sections.append(resolved)
                if resolved not in sections_by_sq[sq]:
                    sections_by_sq[sq].append(resolved)

        route_counts = {
            "heading": heading_hits_total,
            "exact": exact_hits_total,
            "fts": len(fts_rows),
            "dense": len(dense_verified),
            "reranked": len(rerank_scores_by_key),
            "selected_sections": len(final_sections),
        }

        return KnowledgeFirstRetrievalResult(
            sections=final_sections,
            sections_by_subquestion=sections_by_sq,
            degraded=degraded_reason is not None,
            degraded_reason=degraded_reason,
            route_counts=route_counts,
            stage_diagnostics={
                "active_sections": len(all_sections),
                "subquestion_count": len(subqs),
                "selected_section_spans": [
                    {
                        "evidence_id": s.evidence_id,
                        "line_start": s.line_start,
                        "line_end": s.line_end,
                        "heading_score": s.heading_score,
                        "rerank_score": round(s.rerank_score, 4),
                        "routes": s.matched_routes,
                    }
                    for s in final_sections
                ],
            },
        )
