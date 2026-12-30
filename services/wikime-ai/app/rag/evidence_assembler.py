"""Evidence coverage assessor, structural honesty detector, and bounded corrective loop.

Assesses retrieved sections per :class:`RequestedPart` before answer generation,
flags structural caveats (unseen link contents, struck-through entries, blank
slots, unreadable pages), executes at most one bounded corrective retrieval round
on healthy partial/empty results, and builds a numbered ``[E1]..[Ek]`` citation
packet preserving exact provenance.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from app.chunking.section_chunker import extract_identifiers
from app.rag.question_planner import RequestedPart
from app.rag.safety import wrap_document_evidence
from app.rag.source_retriever import AuthoritativeSection, RetrievalResult

KnowledgeStatus = Literal["supported", "partial", "none", "search_degraded"]
PartStatus = Literal["covered", "partial", "missing"]
StructuralFlag = Literal[
    "LINK_ONLY_CONTENTS_UNSEEN",
    "STRUCK_THROUGH_ENTRIES",
    "BLANK_SLOTS",
    "PARTIAL_SOURCE",
]

_URL_RE = re.compile(r"https?://[^\s<>\"'\]\}]+", flags=re.IGNORECASE)
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)", flags=re.IGNORECASE)
_STRIKETHROUGH_RE = re.compile(
    r"(?:~~[^~\n]+~~|<s>.*?</s>|<del>.*?</del>|\[(?:crossed\s+out|struck\s+through|cancelled|canceled|obsolete)\])",
    flags=re.IGNORECASE | re.DOTALL,
)
_BLANK_SLOT_RE = re.compile(
    r"(?im)(?:^[ \t]*[-*]?[ \t]*[A-Za-z][A-Za-z0-9 _/\-]{1,40}:[ \t]*(?:_{2,}|\[\s*\]|\.\.\.|tbd|todo|n/a)?[ \t]*$"
    r"|(?<!\w)_{3,}(?!\w))"
)
_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "for",
        "from", "had", "has", "have", "how", "i", "in", "is", "it", "me", "my", "of",
        "on", "or", "the", "this", "that", "to", "was", "were", "what", "when", "where",
        "which", "who", "why", "with", "would", "any", "about", "tell", "show", "list",
    }
)


@dataclass(frozen=True, slots=True)
class CorrectiveRoundBudget:
    """Hard ceiling on corrective saved-knowledge retrieval rounds."""

    max_rounds: int = 1
    max_queries: int = 2


@dataclass(frozen=True, slots=True)
class CitationEntry:
    """Verified numbered evidence citation preserving authoritative provenance."""

    eid: str
    section_id: str
    item_id: str
    item_version_id: str
    source_revision_id: str
    line_start: int
    line_end: int
    char_start: int
    char_end: int
    heading_display: str
    exact_text: str
    document_title: str = ""
    source_url: str | None = None
    structural_flags: tuple[StructuralFlag, ...] = ()

    def to_event_dict(self) -> dict[str, Any]:
        collapsed_snippet = " ".join((self.exact_text or "").split())
        if len(collapsed_snippet) > 280:
            collapsed_snippet = collapsed_snippet[:277].rstrip() + "..."
        return {
            "eid": self.eid,
            "label": self.eid,
            "section_id": self.section_id,
            "item_id": self.item_id,
            "item_version_id": self.item_version_id,
            "version_id": self.item_version_id,
            "source_revision_id": self.source_revision_id,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "heading_display": self.heading_display,
            "section_heading": self.heading_display,
            "exact_text": self.exact_text,
            "document_title": self.document_title,
            "title": self.document_title,
            "snippet": collapsed_snippet,
            "source_url": self.source_url,
            "structural_flags": list(self.structural_flags),
        }


@dataclass(frozen=True, slots=True)
class PartCoverage:
    """Coverage assessment for one requested part of the user's question."""

    part_id: str
    query: str
    status: PartStatus
    matched_eids: tuple[str, ...]
    reason: str = ""


@dataclass(frozen=True, slots=True)
class EvidencePacket:
    """Assembled citation packet handed to the grounded answerer and verification gate."""

    knowledge_status: KnowledgeStatus
    citations: tuple[CitationEntry, ...]
    part_coverages: tuple[PartCoverage, ...]
    structural_flags: tuple[StructuralFlag, ...]
    missing_parts: tuple[str, ...]
    corrective_rounds_used: int
    corrective_queries_used: int
    degraded: bool
    degraded_reason: str | None
    route_counts: dict[str, int]

    def citation_map(self) -> dict[str, CitationEntry]:
        return {entry.eid: entry for entry in self.citations}

    def format_for_prompt(self) -> str:
        """Render numbered XML-isolated ``[E1]..[Ek]`` evidence blocks for LLM prompts."""
        if not self.citations:
            return "<document_evidence>\n(no evidence)\n</document_evidence>"
        blocks: list[str] = []
        for entry in self.citations:
            meta: list[str] = [f"eid={entry.eid}"]
            if entry.document_title:
                meta.append(f"document={entry.document_title}")
            if entry.heading_display:
                meta.append(f"section={entry.heading_display}")
            meta.append(f"lines={entry.line_start}-{entry.line_end}")
            if entry.structural_flags:
                meta.append(f"flags={','.join(entry.structural_flags)}")
            body = wrap_document_evidence(entry.exact_text)
            blocks.append(f"[{entry.eid}] ({', '.join(meta)})\n{body}")
        return "\n\n".join(blocks)


def detect_structural_flags(
    text: str,
    *,
    unreadable_pages: Sequence[int] = (),
) -> tuple[StructuralFlag, ...]:
    """Detect deterministic structural honesty flags for a section."""
    flags: list[StructuralFlag] = []
    body = text or ""

    if unreadable_pages:
        flags.append("PARTIAL_SOURCE")

    if _STRIKETHROUGH_RE.search(body):
        flags.append("STRUCK_THROUGH_ENTRIES")

    if _BLANK_SLOT_RE.search(body):
        flags.append("BLANK_SLOTS")

    if _URL_RE.search(body):
        # Strip markdown links and bare URLs to inspect whether descriptive context exists.
        without_links = _MD_LINK_RE.sub(r"\1", body)
        without_urls = _URL_RE.sub(" ", without_links)
        meaningful_words = [
            tok for tok in _WORD_RE.findall(without_urls) if tok.casefold() not in _STOPWORDS
        ]
        # Flag link-only lines or URLs with sparse surrounding notes.
        has_bare_link_line = any(
            line.strip().lstrip("-*•0123456789.) ").strip()
            and _URL_RE.fullmatch(line.strip().lstrip("-*•0123456789.) ").strip())
            for line in body.splitlines()
        )
        if has_bare_link_line or len(meaningful_words) <= 12:
            flags.append("LINK_ONLY_CONTENTS_UNSEEN")

    return tuple(flags)


def _content_tokens(text: str) -> set[str]:
    return {
        tok.casefold()
        for tok in _WORD_RE.findall(text or "")
        if len(tok) >= 2 and tok.casefold() not in _STOPWORDS
    }


def _normalize_ws(text: str) -> str:
    return " ".join((text or "").split())


def _parse_answerability_result(
    raw: Any,
    matched: Sequence[CitationEntry],
) -> PartCoverage | None:
    """Validate span-grounded answerability output; return ``None`` if malformed."""
    if raw is None:
        return None
    if isinstance(raw, dict):
        status = raw.get("status")
        supporting_eids = raw.get("supporting_eids")
        exact_quotes = raw.get("exact_quotes")
        reason = raw.get("reason", "")
    else:
        status = getattr(raw, "status", None)
        supporting_eids = getattr(raw, "supporting_eids", None)
        exact_quotes = getattr(raw, "exact_quotes", None)
        reason = getattr(raw, "reason", "")

    if not isinstance(status, str):
        return None
    norm_status = status.strip().lower()
    if norm_status not in ("covered", "partial", "missing"):
        return None
    if not isinstance(supporting_eids, (list, tuple)) or not isinstance(exact_quotes, (list, tuple)):
        return None

    matched_map = {e.eid: e for e in matched}
    corpus_by_eid = {
        e.eid: _normalize_ws(f"{e.heading_display}\n{e.exact_text}")
        for e in matched
    }
    valid_eids: list[str] = []
    seen_eids: set[str] = set()
    invalid_eid_seen = False
    for raw_eid in supporting_eids:
        eid = str(raw_eid or "").strip()
        if eid in matched_map:
            if eid not in seen_eids:
                valid_eids.append(eid)
                seen_eids.add(eid)
        else:
            invalid_eid_seen = True

    if norm_status == "missing":
        return PartCoverage(
            part_id="",
            query="",
            status="missing",
            matched_eids=(),
            reason=str(reason or "answerability_missing").strip() or "answerability_missing",
        )

    # For covered / partial, supporting_eids and verbatim exact_quotes are strictly required.
    cleaned_quotes = [str(q or "").strip() for q in exact_quotes if str(q or "").strip()]
    if not valid_eids or not cleaned_quotes:
        return PartCoverage(
            part_id="",
            query="",
            status="missing",
            matched_eids=(),
            reason="answerability_missing_quotes",
        )

    verified_eids: list[str] = []
    verified_count = 0
    for quote in cleaned_quotes:
        norm_quote = _normalize_ws(quote)
        matched_quote_eids = [eid for eid in valid_eids if norm_quote in corpus_by_eid[eid]]
        if matched_quote_eids:
            verified_count += 1
            for eid in matched_quote_eids:
                if eid not in verified_eids:
                    verified_eids.append(eid)

    all_quotes_verified = verified_count == len(cleaned_quotes)
    if all_quotes_verified and not invalid_eid_seen:
        return PartCoverage(
            part_id="",
            query="",
            status=norm_status,  # type: ignore[arg-type]
            matched_eids=tuple(valid_eids),
            reason=str(reason or norm_status).strip() or norm_status,
        )

    # Fail closed: preserve partial ONLY if at least one verbatim quote was verified.
    if verified_count > 0 and verified_eids:
        return PartCoverage(
            part_id="",
            query="",
            status="partial",
            matched_eids=tuple(verified_eids),
            reason="answerability_unverified_quote_partial",
        )

    return PartCoverage(
        part_id="",
        query="",
        status="missing",
        matched_eids=(),
        reason="answerability_quote_verification_failed",
    )


async def _assess_part(
    original_query: str,
    part: RequestedPart,
    citations: Sequence[CitationEntry],
    section_part_map: dict[str, set[str]],
    *,
    assess_answerability: Callable[[str, RequestedPart, Sequence[CitationEntry]], Any] | None = None,
) -> PartCoverage:
    part_tokens = _content_tokens(part.query)
    required_ids = list(part.exact_identifiers) or [
        ident.value for ident in extract_identifiers(part.query)
    ]

    matched: list[CitationEntry] = []
    best_overlap = 0.0
    for entry in citations:
        sec_text = f"{entry.heading_display}\n{entry.exact_text}"
        sec_tokens = _content_tokens(sec_text)
        has_id_match = bool(
            required_ids and any(rid.casefold() in sec_text.casefold() for rid in required_ids)
        )
        overlap = (len(part_tokens & sec_tokens) / len(part_tokens)) if part_tokens else 0.0

        if part.part_id in section_part_map.get(entry.section_id, set()):
            # When span-grounded answerability is enabled, allow paraphrased retrieved sections through.
            if assess_answerability is None and part_tokens and overlap == 0.0 and not has_id_match:
                continue
            matched.append(entry)
            best_overlap = max(best_overlap, overlap)
            continue

        overlap_threshold = 0.25 if assess_answerability is not None else 0.35
        if (part_tokens and overlap >= overlap_threshold) or has_id_match:
            matched.append(entry)
            best_overlap = max(best_overlap, overlap)

    if not matched:
        return PartCoverage(
            part_id=part.part_id,
            query=part.query,
            status="missing",
            matched_eids=(),
            reason="no_matching_section",
        )

    combined_text = "\n".join(f"{e.heading_display}\n{e.exact_text}" for e in matched)
    combined_lower = combined_text.casefold()
    combined_tokens = _content_tokens(combined_text)
    combined_overlap = (
        len(part_tokens & combined_tokens) / len(part_tokens) if part_tokens else 1.0
    )
    missing_ids = [rid for rid in required_ids if rid.casefold() not in combined_lower]
    matched_eids = tuple(e.eid for e in matched)

    if missing_ids:
        return PartCoverage(
            part_id=part.part_id,
            query=part.query,
            status="partial",
            matched_eids=matched_eids,
            reason=f"missing_identifiers:{','.join(missing_ids)}",
        )

    if any("PARTIAL_SOURCE" in e.structural_flags for e in matched):
        return PartCoverage(
            part_id=part.part_id,
            query=part.query,
            status="partial",
            matched_eids=matched_eids,
            reason="partial_source_unreadable_pages",
        )

    if assess_answerability is not None:
        try:
            raw_verdict = await _invoke(assess_answerability, original_query, part, tuple(matched))
        except Exception as exc:  # noqa: BLE001 - preserve citations and surface outage cleanly
            return PartCoverage(
                part_id=part.part_id,
                query=part.query,
                status="partial",
                matched_eids=matched_eids,
                reason=f"answerability_error:{type(exc).__name__}",
            )
        parsed = _parse_answerability_result(raw_verdict, matched)
        if parsed is None:
            return PartCoverage(
                part_id=part.part_id,
                query=part.query,
                status="partial",
                matched_eids=matched_eids,
                reason="answerability_malformed",
            )
        return PartCoverage(
            part_id=part.part_id,
            query=part.query,
            status=parsed.status,
            matched_eids=parsed.matched_eids,
            reason=parsed.reason,
        )

    # Backward-compatible conservative heuristic fallback when assess_answerability is None.
    if part_tokens and combined_overlap < 0.75 and max(best_overlap, combined_overlap) < 0.75:
        return PartCoverage(
            part_id=part.part_id,
            query=part.query,
            status="partial",
            matched_eids=matched_eids,
            reason="heuristic_fallback:incomplete_lexical_coverage",
        )

    return PartCoverage(
        part_id=part.part_id,
        query=part.query,
        status="covered",
        matched_eids=matched_eids,
        reason="heuristic_fallback:covered",
    )


def _merge_route_counts(base: dict[str, int], extra: dict[str, int]) -> dict[str, int]:
    merged = dict(base)
    for key, val in extra.items():
        merged[key] = merged.get(key, 0) + int(val)
    return merged


def _build_citations(sections: Sequence[AuthoritativeSection]) -> list[CitationEntry]:
    citations: list[CitationEntry] = []
    for idx, sec in enumerate(sections, start=1):
        flags = detect_structural_flags(sec.exact_text, unreadable_pages=sec.unreadable_pages)
        citations.append(
            CitationEntry(
                eid=f"E{idx}",
                section_id=sec.section_id,
                item_id=sec.item_id,
                item_version_id=sec.item_version_id,
                source_revision_id=sec.source_revision_id,
                line_start=sec.line_start,
                line_end=sec.line_end,
                char_start=sec.char_start,
                char_end=sec.char_end,
                heading_display=sec.heading_display,
                exact_text=sec.exact_text,
                document_title=sec.document_title,
                source_url=sec.source_url,
                structural_flags=flags,
            )
        )
    return citations


async def _invoke(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    result = fn(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result


class EvidenceAssembler:
    """Builds verified ``[E1]..[Ek]`` evidence packets with at most 1 corrective round."""

    def __init__(
        self,
        *,
        corrective_budget: CorrectiveRoundBudget | None = None,
        max_sections: int = 8,
        assess_answerability: Callable[[str, RequestedPart, Sequence[CitationEntry]], Any] | None = None,
    ) -> None:
        self._budget = corrective_budget or CorrectiveRoundBudget()
        self._max_sections = max(1, max_sections)
        self._assess_answerability = assess_answerability

    async def _evaluate(
        self,
        *,
        original_query: str,
        sections: Sequence[AuthoritativeSection],
        parts: Sequence[RequestedPart],
        degraded: bool,
        degraded_reason: str | None,
        route_counts: dict[str, int],
        corrective_rounds_used: int,
        corrective_queries_used: int,
    ) -> EvidencePacket:
        citations = _build_citations(sections[: self._max_sections])
        section_part_map: dict[str, set[str]] = {
            sec.section_id: set(sec.matched_part_ids) for sec in sections[: self._max_sections]
        }

        coverages_list: list[PartCoverage] = []
        for part in parts:
            coverages_list.append(
                await _assess_part(
                    original_query,
                    part,
                    citations,
                    section_part_map,
                    assess_answerability=self._assess_answerability,
                )
            )
        coverages = tuple(coverages_list)
        missing_parts = tuple(cov.part_id for cov in coverages if cov.status == "missing")
        all_flags: list[StructuralFlag] = []
        for entry in citations:
            for flag in entry.structural_flags:
                if flag not in all_flags:
                    all_flags.append(flag)

        if degraded:
            knowledge_status: KnowledgeStatus = "search_degraded"
        elif not citations or (coverages and all(c.status == "missing" for c in coverages)):
            knowledge_status = "none"
        elif coverages and all(c.status == "covered" for c in coverages):
            knowledge_status = "supported"
        else:
            knowledge_status = "partial"

        return EvidencePacket(
            knowledge_status=knowledge_status,
            citations=tuple(citations),
            part_coverages=coverages,
            structural_flags=tuple(all_flags),
            missing_parts=missing_parts,
            corrective_rounds_used=corrective_rounds_used,
            corrective_queries_used=corrective_queries_used,
            degraded=degraded,
            degraded_reason=degraded_reason,
            route_counts=dict(route_counts),
        )

    async def assemble(
        self,
        *,
        workspace_id: str,
        original_query: str,
        requested_parts: Sequence[RequestedPart],
        initial_result: RetrievalResult,
        corrective_retrieve: Callable[[str, list[RequestedPart]], Any] | None = None,
        corrective_parts_builder: Callable[[list[PartCoverage]], Any] | None = None,
    ) -> EvidencePacket:
        """Assemble evidence packet, running at most one bounded corrective round on healthy gaps."""
        parts = list(requested_parts) or [RequestedPart(part_id="P1", query=original_query)]
        sections = list(initial_result.sections)
        degraded = initial_result.degraded
        degraded_reason = initial_result.degraded_reason
        route_counts = dict(initial_result.route_counts)
        corrective_rounds_used = 0
        corrective_queries_used = 0

        packet = await self._evaluate(
            original_query=original_query,
            sections=sections,
            parts=parts,
            degraded=degraded,
            degraded_reason=degraded_reason,
            route_counts=route_counts,
            corrective_rounds_used=corrective_rounds_used,
            corrective_queries_used=corrective_queries_used,
        )

        # At most max_rounds bounded corrective saved-knowledge round ONLY when healthy search missed/partial.
        while (
            corrective_retrieve is not None
            and not degraded
            and packet.knowledge_status in ("partial", "none")
            and corrective_rounds_used < self._budget.max_rounds
            and corrective_queries_used < self._budget.max_queries
        ):
            gap_coverages = [c for c in packet.part_coverages if c.status in ("missing", "partial")]
            if not gap_coverages:
                break

            remaining_queries = self._budget.max_queries - corrective_queries_used
            if corrective_parts_builder is not None:
                candidate_parts = list(await _invoke(corrective_parts_builder, gap_coverages) or ())
            else:
                part_lookup = {p.part_id: p for p in parts}
                candidate_parts = [part_lookup[c.part_id] for c in gap_coverages if c.part_id in part_lookup]

            bounded_parts = candidate_parts[:remaining_queries]
            if not bounded_parts:
                break

            corrective_rounds_used += 1
            corrective_queries_used += len(bounded_parts)
            retry_result: RetrievalResult = await _invoke(
                corrective_retrieve,
                workspace_id,
                bounded_parts,
            )

            route_counts = _merge_route_counts(route_counts, retry_result.route_counts)
            if retry_result.degraded:
                degraded = True
                degraded_reason = "; ".join(
                    r for r in (degraded_reason, retry_result.degraded_reason) if r
                ) or "corrective_retrieval_degraded"

            seen_ids = {s.section_id for s in sections}
            for sec in retry_result.sections:
                if sec.section_id not in seen_ids:
                    sections.append(sec)
                    seen_ids.add(sec.section_id)

            route_counts["selected"] = min(len(sections), self._max_sections)
            packet = await self._evaluate(
                original_query=original_query,
                sections=sections,
                parts=parts,
                degraded=degraded,
                degraded_reason=degraded_reason,
                route_counts=route_counts,
                corrective_rounds_used=corrective_rounds_used,
                corrective_queries_used=corrective_queries_used,
            )

        return packet


__all__ = [
    "CitationEntry",
    "CorrectiveRoundBudget",
    "EvidenceAssembler",
    "EvidencePacket",
    "KnowledgeStatus",
    "PartCoverage",
    "PartStatus",
    "StructuralFlag",
    "detect_structural_flags",
]
