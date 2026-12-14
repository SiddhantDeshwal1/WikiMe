"""Faithful summary synthesis, deterministic/model verification, and presentation audit.

Implements Phase 4 Stage 4.2 task P04.S2.T3:
- Synthesizes summaries strictly from verified, span-resolved supported
  assertions and their source blocks (emitting 0 LLM calls and an empty
  ``faithful_summary=""`` when zero supported assertions exist).
- Validates every model-generated ``SummaryStatementCandidate`` through strict
  span resolution (``resolve_evidence_refs``), assertion-ID allowlisting,
  ``check_assertion_deterministically``, and optional ``VERIFY_MODEL``
  (``AssertionVerification``), stripping unsupported statements into
  ``rejected_statements``.
- Enforces the architectural invariant ``canonical_summary_is_evidence = False``
  and provides ``audit_user_presentation_summary`` so user presentation edits
  cannot become an unverified backdoor for canonical facts.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Literal

from pydantic import ConfigDict, Field
from wikime_db.contracts import (
    Assertion,
    AssertionKind,
    AssertionPolarity,
    AssertionVerification,
    IdentifierStr,
    ModelEvidenceRef,
    NonEmptyStr,
    ResolvedEvidenceSpan,
    StrictContractModel,
    VerificationVerdict,
)

from app.extraction.deterministic_support import (
    _SPECULATIVE_PROPOSAL_RE,
    _extract_negation_markers,
    _extract_numeric_tokens,
    _find_identifier_spans,
    _has_non_url_question_mark,
    _has_unnegated_decision_confirmation,
    _identifier_supported_in_evidence,
    _numeric_token_supported,
    _NumericToken,
    check_assertion_deterministically,
    extract_identifiers,
)
from app.extraction.lossless_parser import LosslessParsedDocument
from app.extraction.v2_prompts import (
    build_assertion_verifier_messages,
    build_faithful_summary_messages,
)
from app.extraction.v2_span_resolver import resolve_evidence_refs
from app.nvidia.protocols import ChatModel

# ---------------------------------------------------------------------------
# Provider schema models
# ---------------------------------------------------------------------------


class SummaryStatementCandidate(StrictContractModel):
    """Provider output contract for a single grounded summary statement."""

    text: NonEmptyStr
    supporting_assertion_ids: list[IdentifierStr] = Field(default_factory=list)
    evidence_refs: list[ModelEvidenceRef] = Field(min_length=1)


class FaithfulSummaryExtraction(StrictContractModel):
    """Provider output contract for STRUCTURE_MODEL faithful summary synthesis."""

    title: NonEmptyStr
    statements: list[SummaryStatementCandidate] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Verified summary & presentation audit contracts
# ---------------------------------------------------------------------------


class VerifiedSummaryStatement(StrictContractModel):
    """Per-statement verification record for a synthesized summary statement."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    statement_index: int = Field(ge=0)
    text: str
    supported: bool
    resolved_spans: list[ResolvedEvidenceSpan] = Field(default_factory=list)
    supporting_assertion_ids: list[str] = Field(default_factory=list)
    issue_codes: list[str] = Field(default_factory=list)


class V2FaithfulSummaryResult(StrictContractModel):
    """Verified faithful summary output; summaries are never authoritative evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source_revision_id: str
    manifest_fingerprint: str
    title: str
    faithful_summary: str
    verified_statements: list[VerifiedSummaryStatement] = Field(default_factory=list)
    rejected_statements: list[VerifiedSummaryStatement] = Field(default_factory=list)
    canonical_summary_is_evidence: Literal[False] = False


class PresentationSummaryAudit(StrictContractModel):
    """Deterministic audit of a user-edited presentation summary against verified facts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    presentation_summary: str
    contains_novel_claims: bool
    requires_correction_workflow: bool
    matched_supported_statements: list[str] = Field(default_factory=list)
    novel_unverified_segments: list[str] = Field(default_factory=list)
    can_update_presentation_only: bool


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_WORD_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z'-]*")
_CAPITALIZED_WORD_RE = re.compile(r"\b[A-Z][A-Za-z0-9'-]{1,}\b")
_SENTENCE_BOUNDARY_RE = re.compile(r"(?<=[.!?।])\s+")
_LIST_OR_HEADING_PREFIX_RE = re.compile(r"^(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+)")

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "about",
        "above",
        "after",
        "again",
        "against",
        "all",
        "also",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "below",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "down",
        "during",
        "each",
        "few",
        "for",
        "from",
        "further",
        "had",
        "has",
        "have",
        "having",
        "he",
        "her",
        "here",
        "hers",
        "herself",
        "him",
        "himself",
        "his",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "itself",
        "just",
        "me",
        "more",
        "most",
        "my",
        "myself",
        "no",
        "nor",
        "not",
        "now",
        "of",
        "off",
        "on",
        "once",
        "only",
        "or",
        "other",
        "our",
        "ours",
        "ourselves",
        "out",
        "over",
        "own",
        "per",
        "s",
        "same",
        "set",
        "she",
        "should",
        "so",
        "some",
        "such",
        "t",
        "than",
        "that",
        "the",
        "their",
        "theirs",
        "them",
        "themselves",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "under",
        "until",
        "up",
        "using",
        "very",
        "via",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        "yours",
        "yourself",
        "yourselves",
    }
)


def _validate_identifier(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value):
        raise ValueError(f"{field_name} must be non-empty and contain no whitespace.")
    return value


def _infer_statement_kind_and_polarity(
    text: str,
) -> tuple[AssertionKind, AssertionPolarity]:
    """Infer synthetic kind/polarity from candidate text so faithful hedges/negations pass
    deterministic checks while dropped negations and coerced proposals still fail.
    """
    if _extract_negation_markers(text):
        return AssertionKind.FACT, AssertionPolarity.NEGATIVE
    if _has_non_url_question_mark(text):
        return AssertionKind.QUESTION, AssertionPolarity.UNCERTAIN
    if _SPECULATIVE_PROPOSAL_RE.search(text) and not _has_unnegated_decision_confirmation(text):
        return AssertionKind.HYPOTHESIS, AssertionPolarity.UNCERTAIN
    return AssertionKind.FACT, AssertionPolarity.AFFIRMATIVE


def _span_matches_document(
    span: ResolvedEvidenceSpan,
    document: LosslessParsedDocument,
    *,
    source_revision_id: str,
) -> bool:
    if span.source_revision_id != source_revision_id:
        return False
    source_len = len(document.source_text)
    if span.start < 0 or span.end <= span.start or span.end > source_len:
        return False
    return document.source_text[span.start : span.end] == span.quotation


def _light_stem(word: str) -> str:
    """Deterministic light suffix normalization for passive/tense/plural rewording."""
    lower = word.lower()
    if len(lower) <= 4:
        return lower
    for suffix in ("ingly", "edly", "ation", "tions", "ments", "ment", "ness", "ing", "ies", "ied", "es", "ed", "s"):
        if lower.endswith(suffix) and len(lower) - len(suffix) >= 3:
            if suffix in ("ies", "ied"):
                return lower[:-3] + "y"
            return lower[: -len(suffix)]
    return lower


def _mask_tokens_for_words(text: str) -> str:
    """Mask identifier and numeric+unit spans before extracting plain prose words."""
    ranges = [(start, end) for start, end, _ in _find_identifier_spans(text)]
    masked = text
    if ranges:
        chars = list(masked)
        for start, end in ranges:
            for idx in range(start, end):
                chars[idx] = " "
        masked = "".join(chars)
    for tok in _extract_numeric_tokens(text):
        if tok.raw:
            masked = masked.replace(tok.raw, " " * len(tok.raw))
    return masked


def _extract_content_words(text: str) -> list[str]:
    masked = _mask_tokens_for_words(text)
    words: list[str] = []
    for match in _WORD_TOKEN_RE.finditer(masked):
        word = match.group(0).lower().strip("'-")
        if len(word) < 2 or word in _STOPWORDS:
            continue
        words.append(word)
    return words


def _extract_non_initial_capitalized_entities(text: str) -> list[str]:
    """Return capitalized proper-noun-like tokens appearing after the opening token."""
    masked = _mask_tokens_for_words(text)
    entities: list[str] = []
    first_word_match = _WORD_TOKEN_RE.search(masked)
    first_start = first_word_match.start() if first_word_match else -1
    for match in _CAPITALIZED_WORD_RE.finditer(masked):
        if match.start() == first_start:
            continue
        token = match.group(0)
        if token.lower() in _STOPWORDS:
            continue
        entities.append(token)
    return entities


def _split_presentation_segments(text: str) -> list[str]:
    """Split a presentation summary into clean segments without breaking URLs/versions/decimals."""
    if not text or not text.strip():
        return []

    segments: list[str] = []
    for raw_line in text.splitlines():
        cleaned_line = _LIST_OR_HEADING_PREFIX_RE.sub("", raw_line.strip()).strip()
        if not cleaned_line:
            continue

        # Mask identifier spans and decimal dots so sentence splitting never cuts URLs,
        # versions (v1.2.3), dotted identifiers, or decimal numbers.
        chars = list(cleaned_line)
        for start, end, _ in _find_identifier_spans(cleaned_line):
            for idx in range(start, end):
                chars[idx] = "x"
        for idx in range(1, len(cleaned_line) - 1):
            if cleaned_line[idx] == "." and cleaned_line[idx - 1].isdigit() and cleaned_line[idx + 1].isdigit():
                chars[idx] = "x"
        masked = "".join(chars)

        last_pos = 0
        for match in _SENTENCE_BOUNDARY_RE.finditer(masked):
            part = cleaned_line[last_pos : match.start()].strip()
            if part:
                segments.append(part)
            last_pos = match.end()
        tail = cleaned_line[last_pos:].strip()
        if tail:
            segments.append(tail)

    return segments


class _AssertionCorpusEntry:
    """Precomputed lexical/symbolic profile for one verified supported Assertion."""

    def __init__(
        self,
        assertion: Assertion,
        spans: Sequence[ResolvedEvidenceSpan],
    ) -> None:
        self.assertion = assertion
        self.spans = list(spans)
        combined = "\n".join([assertion.text, *(span.quotation for span in spans)])
        self.combined_text = combined
        self.identifiers = set(extract_identifiers(combined))
        self.numeric_tokens: list[_NumericToken] = _extract_numeric_tokens(combined)
        self.words = set(_extract_content_words(combined))
        self.stems = {_light_stem(word) for word in self.words}
        self.negations = _extract_negation_markers(combined)
        self.is_speculative = (
            assertion.kind in (AssertionKind.HYPOTHESIS, AssertionKind.QUESTION)
            or (
                (
                    bool(_SPECULATIVE_PROPOSAL_RE.search(combined))
                    or _has_non_url_question_mark(combined)
                )
                and not _has_unnegated_decision_confirmation(combined)
            )
        )


def _segment_overlap_score(segment_words: Sequence[str], segment_stems: Sequence[str], segment_idents: Sequence[str], segment_nums: Sequence[_NumericToken], entry: _AssertionCorpusEntry) -> int:
    score = 0
    for ident in segment_idents:
        if _identifier_supported_in_evidence(ident, entry.combined_text, entry.identifiers):
            score += 3
    for tok in segment_nums:
        if _numeric_token_supported(tok, entry.numeric_tokens):
            score += 3
    for word, stem in zip(segment_words, segment_stems, strict=True):
        if word in entry.words or stem in entry.stems:
            score += 1
    return score


def _is_segment_supported(
    segment: str,
    entries: Sequence[_AssertionCorpusEntry],
    *,
    corpus_text: str,
    corpus_identifiers: set[str],
    corpus_numeric_tokens: Sequence[_NumericToken],
    corpus_words: set[str],
    corpus_stems: set[str],
    corpus_lower: str,
) -> bool:
    segment_idents = extract_identifiers(segment)
    for ident in segment_idents:
        if not _identifier_supported_in_evidence(ident, corpus_text, corpus_identifiers):
            return False

    segment_nums = _extract_numeric_tokens(segment)
    for tok in segment_nums:
        if not _numeric_token_supported(tok, corpus_numeric_tokens):
            return False

    segment_words = _extract_content_words(segment)
    segment_stems = [_light_stem(word) for word in segment_words]

    # Check mid-sentence capitalized entity tokens against supported corpus.
    for entity in _extract_non_initial_capitalized_entities(segment):
        entity_lower = entity.lower()
        if (
            entity_lower not in corpus_words
            and _light_stem(entity_lower) not in corpus_stems
            and not re.search(rf"\b{re.escape(entity)}\b", corpus_text)
        ):
            return False

    # Rank matching assertions to verify polarity and uncertainty alignment.
    scored_entries = [
        (
            _segment_overlap_score(
                segment_words, segment_stems, segment_idents, segment_nums, entry
            ),
            entry,
        )
        for entry in entries
    ]
    matched_entries = [entry for score, entry in scored_entries if score > 0]
    if not matched_entries:
        return False

    best_score, best_entry = max(scored_entries, key=lambda item: item[0])
    if best_score <= 0:
        return False

    seg_negations = _extract_negation_markers(segment)
    if seg_negations:
        if not any(entry.negations for entry in matched_entries):
            return False
    elif best_entry.negations:
        return False

    if best_entry.is_speculative:
        seg_has_uncertainty = (
            bool(_SPECULATIVE_PROPOSAL_RE.search(segment))
            or _has_non_url_question_mark(segment)
        )
        if not seg_has_uncertainty:
            return False

    # Check content-word coverage against the supported corpus.
    matched_content = 0
    novel_words: list[str] = []
    for word, stem in zip(segment_words, segment_stems, strict=True):
        if word in corpus_words or stem in corpus_stems or re.search(rf"\b{re.escape(word)}\b", corpus_lower):
            matched_content += 1
        else:
            novel_words.append(word)

    total_factual_items = len(segment_words) + len(segment_idents) + len(segment_nums)
    if total_factual_items == 0:
        return False

    if len(novel_words) >= 2:
        return False
    return not (novel_words and (len(novel_words) / total_factual_items) > 0.35)


# ---------------------------------------------------------------------------
# Public synthesizer & presentation audit
# ---------------------------------------------------------------------------


class V2FaithfulSummarySynthesizer:
    """Synthesizes and verifies grounded v2 summaries strictly from supported assertions."""

    def __init__(
        self,
        chat_model: ChatModel | None = None,
        structure_model: str | None = None,
        verify_model: str | None = None,
        max_tokens: int = 1024,
    ) -> None:
        if max_tokens < 1:
            raise ValueError("max_tokens must be >= 1.")
        self._chat_model = chat_model
        self._structure_model = (
            structure_model.strip()
            if isinstance(structure_model, str) and structure_model.strip()
            else None
        )
        self._verify_model = (
            verify_model.strip()
            if isinstance(verify_model, str) and verify_model.strip()
            else None
        )
        self._max_tokens = max_tokens

    async def generate_faithful_summary(
        self,
        document: LosslessParsedDocument,
        *,
        source_revision_id: str,
        manifest_fingerprint: str,
        supported_assertions: Sequence[Assertion],
        resolved_spans_by_assertion_id: Mapping[str, Sequence[ResolvedEvidenceSpan]],
        document_title: str | None = None,
        excluded_assertion_ids: Iterable[str] = (),
    ) -> V2FaithfulSummaryResult:
        """Generate a verified faithful summary strictly from supported assertions.

        Emits zero model calls and returns ``faithful_summary=""`` if no valid
        supported assertions remain after filtering ``excluded_assertion_ids`` and
        verifying resolved evidence spans.
        """
        rev_id = _validate_identifier(source_revision_id, "source_revision_id")
        fp = _validate_identifier(manifest_fingerprint, "manifest_fingerprint")

        raw_title = (
            document_title
            if isinstance(document_title, str) and document_title.strip()
            else document.document_title
        )
        effective_title = (
            raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else ""
        )

        excluded_set = {
            item.strip()
            for item in excluded_assertion_ids
            if isinstance(item, str) and item.strip()
        }

        eligible_assertions: list[Assertion] = []
        eligible_spans_by_id: dict[str, list[ResolvedEvidenceSpan]] = {}
        seen_ids: set[str] = set()

        for assertion in supported_assertions:
            if assertion.assertion_id in excluded_set or assertion.assertion_id in seen_ids:
                continue
            if not assertion.text.strip():
                continue
            raw_spans = resolved_spans_by_assertion_id.get(assertion.assertion_id)
            if not raw_spans:
                continue
            valid_spans = [
                span
                for span in raw_spans
                if _span_matches_document(span, document, source_revision_id=rev_id)
            ]
            if not valid_spans:
                continue
            seen_ids.add(assertion.assertion_id)
            eligible_assertions.append(assertion)
            eligible_spans_by_id[assertion.assertion_id] = valid_spans

        if not document.blocks or not eligible_assertions:
            return V2FaithfulSummaryResult(
                source_revision_id=rev_id,
                manifest_fingerprint=fp,
                title=effective_title,
                faithful_summary="",
                verified_statements=[],
                rejected_statements=[],
                canonical_summary_is_evidence=False,
            )

        if self._chat_model is None:
            return self._assemble_deterministic_summary(
                document,
                source_revision_id=rev_id,
                manifest_fingerprint=fp,
                title=effective_title,
                eligible_assertions=eligible_assertions,
                eligible_spans_by_id=eligible_spans_by_id,
            )

        # Restrict prompt evidence blocks to blocks referenced by eligible supported assertions.
        cited_block_ids = {
            span.block_id
            for spans in eligible_spans_by_id.values()
            for span in spans
        }
        evidence_blocks = [
            block.to_source_block_span().model_dump(mode="json")
            for block in document.blocks
            if block.block_id in cited_block_ids
        ]
        if not evidence_blocks:
            return V2FaithfulSummaryResult(
                source_revision_id=rev_id,
                manifest_fingerprint=fp,
                title=effective_title,
                faithful_summary="",
                verified_statements=[],
                rejected_statements=[],
                canonical_summary_is_evidence=False,
            )

        serialized_assertions = [
            assertion.model_dump(mode="json") for assertion in eligible_assertions
        ]
        messages = build_faithful_summary_messages(
            serialized_assertions,
            evidence_blocks,
            source_revision_id=rev_id,
            document_title=effective_title or None,
        )
        extraction = await self._chat_model.generate_structured(
            messages=messages,
            response_model=FaithfulSummaryExtraction,
            model=self._structure_model,
            temperature=0.0,
            max_tokens=self._max_tokens,
            json_schema_name="faithful_summary_extraction",
        )

        source_block_spans = document.to_source_block_spans()
        eligible_id_set = set(eligible_spans_by_id.keys())
        verified_statements: list[VerifiedSummaryStatement] = []
        rejected_statements: list[VerifiedSummaryStatement] = []

        for idx, candidate in enumerate(extraction.statements):
            stmt_text = candidate.text.strip()
            issue_codes: list[str] = []

            cited_assertion_ids = list(candidate.supporting_assertion_ids)
            if any(
                aid in excluded_set or aid not in eligible_id_set
                for aid in cited_assertion_ids
            ):
                issue_codes.append("UNKNOWN_OR_UNSUPPORTED_ASSERTION_ID")

            ref_result = resolve_evidence_refs(
                document,
                candidate.evidence_refs,
                source_revision_id=rev_id,
                source_block_spans=source_block_spans,
            )
            for rejection in ref_result.rejections:
                issue_codes.append(rejection.error_code)

            resolved_spans = list(ref_result.resolved_spans)
            stmt_assertion_id = f"sum_{rev_id}_{idx}"

            if ref_result.is_valid and resolved_spans:
                kind, polarity = _infer_statement_kind_and_polarity(stmt_text)
                synthetic_assertion = Assertion(
                    assertion_id=stmt_assertion_id,
                    text=stmt_text,
                    kind=kind,
                    polarity=polarity,
                    evidence_refs=resolved_spans,
                )
                det_result = check_assertion_deterministically(
                    synthetic_assertion,
                    resolved_spans,
                    source_text=document.source_text,
                )
                issue_codes.extend(det_result.issue_codes)

                # Run optional VERIFY_MODEL verification only when deterministic checks pass.
                if not issue_codes and self._verify_model is not None:
                    verify_messages = build_assertion_verifier_messages(
                        [synthetic_assertion.model_dump(mode="json")],
                        resolved_spans,
                        source_revision_id=rev_id,
                    )
                    verification = await self._chat_model.generate_structured(
                        messages=verify_messages,
                        response_model=AssertionVerification,
                        model=self._verify_model,
                        temperature=0.0,
                        max_tokens=self._max_tokens,
                        json_schema_name="assertion_verification",
                    )
                    if verification.assertion_id != stmt_assertion_id:
                        issue_codes.append("VERIFIER_ASSERTION_ID_MISMATCH")
                    if verification.verdict != VerificationVerdict.SUPPORTED:
                        issue_codes.append(f"VERIFY_{verification.verdict.value}")
                        issue_codes.extend(verification.issue_codes)
                    else:
                        valid_span_ids = {span.span_id for span in resolved_spans}
                        if any(
                            ev_id not in valid_span_ids
                            for ev_id in verification.supporting_evidence_ids
                        ):
                            issue_codes.append("VERIFIER_UNKNOWN_EVIDENCE_ID")

            dedup_codes = list(dict.fromkeys(issue_codes))
            supported = not dedup_codes and ref_result.is_valid
            record = VerifiedSummaryStatement(
                statement_index=idx,
                text=stmt_text,
                supported=supported,
                resolved_spans=resolved_spans,
                supporting_assertion_ids=cited_assertion_ids,
                issue_codes=dedup_codes,
            )
            if supported:
                verified_statements.append(record)
            else:
                rejected_statements.append(record)

        faithful_summary = " ".join(stmt.text for stmt in verified_statements)
        result_title = effective_title or extraction.title.strip()
        return V2FaithfulSummaryResult(
            source_revision_id=rev_id,
            manifest_fingerprint=fp,
            title=result_title,
            faithful_summary=faithful_summary,
            verified_statements=verified_statements,
            rejected_statements=rejected_statements,
            canonical_summary_is_evidence=False,
        )

    def _assemble_deterministic_summary(
        self,
        document: LosslessParsedDocument,
        *,
        source_revision_id: str,
        manifest_fingerprint: str,
        title: str,
        eligible_assertions: Sequence[Assertion],
        eligible_spans_by_id: Mapping[str, list[ResolvedEvidenceSpan]],
    ) -> V2FaithfulSummaryResult:
        verified_statements: list[VerifiedSummaryStatement] = []
        rejected_statements: list[VerifiedSummaryStatement] = []

        for idx, assertion in enumerate(eligible_assertions):
            spans = list(eligible_spans_by_id[assertion.assertion_id])
            det_result = check_assertion_deterministically(
                assertion,
                spans,
                source_text=document.source_text,
            )
            record = VerifiedSummaryStatement(
                statement_index=idx,
                text=assertion.text.strip(),
                supported=det_result.passed,
                resolved_spans=spans,
                supporting_assertion_ids=[assertion.assertion_id],
                issue_codes=list(det_result.issue_codes),
            )
            if det_result.passed:
                verified_statements.append(record)
            else:
                rejected_statements.append(record)

        faithful_summary = " ".join(stmt.text for stmt in verified_statements)
        return V2FaithfulSummaryResult(
            source_revision_id=source_revision_id,
            manifest_fingerprint=manifest_fingerprint,
            title=title,
            faithful_summary=faithful_summary,
            verified_statements=verified_statements,
            rejected_statements=rejected_statements,
            canonical_summary_is_evidence=False,
        )

    def audit_user_presentation_summary(
        self,
        presentation_summary: str,
        *,
        supported_assertions: Sequence[Assertion],
        resolved_spans_by_assertion_id: Mapping[str, Sequence[ResolvedEvidenceSpan]],
        document_title: str | None = None,
    ) -> PresentationSummaryAudit:
        """Audit a user-edited presentation summary against verified assertions and spans.

        Presentation-only text edits remain allowed (``can_update_presentation_only=True``),
        while any novel or unverified claim sets ``contains_novel_claims=True`` and
        ``requires_correction_workflow=True`` so presentation edits can never
        bypass verification into canonical knowledge.
        """
        segments = _split_presentation_segments(presentation_summary)
        clean_title = (
            document_title.strip().casefold()
            if isinstance(document_title, str) and document_title.strip()
            else None
        )

        # Ignore pure title headings when evaluating factual segments.
        factual_segments = [
            seg
            for seg in segments
            if clean_title is None or seg.strip().casefold() != clean_title
        ]

        if not factual_segments:
            return PresentationSummaryAudit(
                presentation_summary=presentation_summary,
                contains_novel_claims=False,
                requires_correction_workflow=False,
                matched_supported_statements=[],
                novel_unverified_segments=[],
                can_update_presentation_only=True,
            )

        entries: list[_AssertionCorpusEntry] = []
        for assertion in supported_assertions:
            spans = resolved_spans_by_assertion_id.get(assertion.assertion_id)
            if not spans:
                continue
            entries.append(_AssertionCorpusEntry(assertion, spans))

        if not entries:
            return PresentationSummaryAudit(
                presentation_summary=presentation_summary,
                contains_novel_claims=True,
                requires_correction_workflow=True,
                matched_supported_statements=[],
                novel_unverified_segments=factual_segments,
                can_update_presentation_only=True,
            )

        corpus_text = "\n".join(entry.combined_text for entry in entries)
        corpus_identifiers = {
            ident for entry in entries for ident in entry.identifiers
        }
        corpus_numeric_tokens = [
            tok for entry in entries for tok in entry.numeric_tokens
        ]
        corpus_words = {word for entry in entries for word in entry.words}
        corpus_stems = {stem for entry in entries for stem in entry.stems}
        corpus_lower = corpus_text.lower()

        matched: list[str] = []
        novel: list[str] = []
        for seg in factual_segments:
            if _is_segment_supported(
                seg,
                entries,
                corpus_text=corpus_text,
                corpus_identifiers=corpus_identifiers,
                corpus_numeric_tokens=corpus_numeric_tokens,
                corpus_words=corpus_words,
                corpus_stems=corpus_stems,
                corpus_lower=corpus_lower,
            ):
                matched.append(seg)
            else:
                novel.append(seg)

        has_novel = bool(novel)
        return PresentationSummaryAudit(
            presentation_summary=presentation_summary,
            contains_novel_claims=has_novel,
            requires_correction_workflow=has_novel,
            matched_supported_statements=matched,
            novel_unverified_segments=novel,
            can_update_presentation_only=True,
        )


__all__ = [
    "FaithfulSummaryExtraction",
    "PresentationSummaryAudit",
    "SummaryStatementCandidate",
    "V2FaithfulSummaryResult",
    "V2FaithfulSummarySynthesizer",
    "VerifiedSummaryStatement",
]
