"""Zero-LLM deterministic query analyzer for knowledge-first chat routing and planning.

Replaces model-based intent classification and model-based query planning for all
substantive turns with bounded, auditable code that preserves exact names, negation,
original wording, multi-part subquestions, and strict per-message fallback permission.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.extraction.deterministic_support import extract_identifiers

DirectIntent = Literal[
    "greeting",
    "upload_guidance",
    "save_proposal",
    "clarification",
    "knowledge_search",
]

QueryOperation = Literal[
    "lookup",
    "exhaustive_list",
    "count",
    "ordinal_slice",
    "status_check",
    "link_check",
    "paired_lookup",
    "set_compare",
    "role_subset",
    "combine_lists",
    "prose_compare",
    "composite",
]

_LEADING_GREETING_RE = re.compile(
    r"^\s*(?:hi+|hello+|hey+|hiya|heya|namaste|namaskar|good\s+(?:morning|afternoon|evening)|gm)"
    r"(?:\s+there)?(?:\s*[!,.:;-]+|\s+)(?=\S)",
    flags=re.IGNORECASE,
)

_EXPLICIT_SAVE_RE = re.compile(
    r"^\s*(?:please\s+)?(?:remember(?:\s+this|\s+that)?|save\s+(?:this(?:\s+note)?|that|a\s+note)"
    r"|store\s+(?:this(?:\s+note)?|that)|add\s+(?:this\s+)?to\s+my\s+notes?|note\s+down)"
    r"\s*(?::|-|\s)\s*(.+)$",
    flags=re.IGNORECASE | re.DOTALL,
)

_MIXED_QUERY_CUE_RE = re.compile(
    r"\b(?:and\s+(?:tell|check|compare|show|ask|see|whether|if|does\s+it\s+conflict|conflict))\b|\?",
    flags=re.IGNORECASE,
)

_UNRESOLVED_DEMONSTRATIVE_RE = re.compile(
    r"^\s*(?:what|how|tell\s+me|explain|show\s+me|check)?\s*"
    r"(?:about\s+|is\s+|was\s+|were\s+|more\s+about\s+)?"
    r"(?:that\s+one|this\s+one|those\s+ones|that\s+thing|it|them|that|those)"
    r"[?!.\s]*$",
    flags=re.IGNORECASE,
)

_QUOTED_SEGMENT_RE = re.compile(r'"[^"\n]*"|\'[^\'\n]*\'|`[^`\n]*`|“[^”\n]*”')

_GENERAL_KNOWLEDGE_PERMISSION_RE = re.compile(
    r"(?:(?:please\s+)?(?:use\s+(?:your\s+)?general\s+knowledge"
    r"|answer\s+(?:from|using|with)\s+(?:your\s+)?general\s+knowledge"
    r"|(?:you\s+(?:may|can)|feel\s+free\s+to|okay\s+to|ok\s+to|go\s+ahead\s+and)\s+use\s+(?:your\s+)?general\s+knowledge"
    r"|fallback\s+to\s+general\s+knowledge"
    r"|outside\s+(?:of\s+)?my\s+notes\s+is\s+(?:ok|okay|fine|allowed))"
    r"(?:\s+if\s+(?:it(?:'s|\s+is)?|that(?:'s|\s+is)?|this(?:'s|\s+is)?|there\s+is\s+nothing)\s+(?:is\s+)?(?:not\s+)?(?:found\s+)?in\s+my\s+(?:saved\s+)?(?:notes?|knowledge|memories?))?)",
    flags=re.IGNORECASE,
)

_PERSONAL_SCOPE_RE = re.compile(
    r"\b(?:my\s+(?:notes?|saved|memories?|memory|list|lists|books?|skills?|plans?|projects?|travel|"
    r"destinations?|malls?|advice|templates?|background|tools?|startup|upcoming|hobbies|laws|"
    r"passport|bookings?|flights?|hotels?|records?|schedule|history|files?|docs?|documents?|"
    r"two\s+\w+|cold[- ]?mail|swe|ml|ai|backend|frontend|interview)"
    r"|i\s+(?:saved|listed|noted|recorded|put|wrote|mapped|filled|fill|have\s+saved|keep|stored)"
    r"|did\s+i\s+(?:save|list|note|record|put|fill|write|map|store)"
    r"|have\s+i\s+(?:saved|listed|noted|recorded|mapped)"
    r"|in\s+my\s+notes?|from\s+my\s+notes?|according\s+to\s+my\s+notes?|across\s+my\s+notes?)\b",
    flags=re.IGNORECASE,
)

_EXHAUSTIVE_CUE_RE = re.compile(
    r"\b(?:list\s+all|list\s+my|list\s+the|all\s+(?:of\s+)?(?:them|my|the)|complete\s+(?:list|checklist)|"
    r"full\s+list|every|exhaustive|which\s+(?:two|three|four|five|six|seven|eight|nine|ten|\d+)|"
    r"tell\s+me\s+the\s+(?:two|three|four|five|six|seven|eight|nine|ten|\d+)|"
    r"what\s+(?:two|three|four|five|six|seven|eight|nine|ten|\d+)|"
    r"what\s+(?:skills|topics|sites|tools|books|projects|things|purposes|programs|destinations|malls)|"
    r"which\s+(?:skills|topics|sites|tools|books|projects|things|programs|malls|laws|roles))\b",
    flags=re.IGNORECASE,
)

_COUNT_CUE_RE = re.compile(r"\b(?:how\s+many|count\s+of|total\s+number)\b", flags=re.IGNORECASE)
_STATUS_CUE_RE = re.compile(
    r"\b(?:struck\s+through|strikethrough|crossed[- ]?out|already\s+existing|active\b|blank|empty|unfilled|fill\s+the\s+\w+\s+slot)\b",
    flags=re.IGNORECASE,
)
_LINK_CUE_RE = re.compile(
    r"\b(?:what\s+exactly\s+did\s+i\s+save|saved\s+under|link\s+i\s+saved|url\s+i\s+saved)\b",
    flags=re.IGNORECASE,
)
_COMBINE_CUE_RE = re.compile(
    r"\b(?:combine|merge|put\s+together|into\s+a\s+complete\s+(?:study\s+)?checklist)\b",
    flags=re.IGNORECASE,
)
_SET_COMPARE_CUE_RE = re.compile(
    r"\b(?:occur\s+in\s+both|shared\b|unique\s+to\s+each|appear\s+only\s+in|compare\s+my\s+two|"
    r"which\s+are\s+\w+[- ]only|only\s+in\s+the\s+(?:first|second|later))\b",
    flags=re.IGNORECASE,
)
_PROSE_COMPARE_CUE_RE = re.compile(
    r"\b(?:how\s+do\s+their\s+openings?\s+differ|background\s+details\s+appear\s+in\s+both|"
    r"cold[- ]?mail\s+templates?)\b",
    flags=re.IGNORECASE,
)

_NUMBER_WORDS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
}

_FIRST_N_RE = re.compile(
    r"\bfirst\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d+)\b",
    flags=re.IGNORECASE,
)
_LAST_N_RE = re.compile(
    r"\b(?:final|last)\s+(one|two|three|four|five|six|seven|eight|nine|ten|\d+)\b",
    flags=re.IGNORECASE,
)
_ROLE_SUBSET_RE = re.compile(
    r"\bgive\s+(one|two|three|four|five|\d+)\s+\w+(?:\s+\w+)?\s+(?:i\s+listed\s+)?for\s+(.+?)\s+and\s+"
    r"(one|two|three|four|five|\d+)\s+(?:different\s+)?\w+(?:\s+\w+)?\s+(?:i\s+listed\s+)?for\s+(.+?)(?:,|\.|with\s+each|$)",
    flags=re.IGNORECASE,
)

_ARROW_PATH_RE = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9 :&/'_-]{1,60})\s*(?:→|->|=>|>)\s*([A-Za-z0-9][A-Za-z0-9 :&/'_-]{1,60})"
)
_WORD_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[:./_-][A-Za-z0-9]+)*")

_STOPWORDS: frozenset[str] = frozenset(
    {
        "a", "about", "according", "across", "afterward", "all", "am", "an", "and",
        "any", "appear", "are", "as", "at", "be", "becoming", "both", "but", "by",
        "can", "check", "could", "did", "do", "does", "each", "exactly", "fill",
        "for", "from", "give", "had", "has", "have", "hello", "hey", "hi", "how",
        "i", "if", "in", "into", "is", "it", "its", "just", "list", "listed",
        "many", "me", "more", "my", "named", "note", "noted", "notes", "occur", "of", "on",
        "only", "or", "our", "please", "put", "recorded", "save", "saved", "should",
        "show", "tell", "that", "the", "their", "them", "there", "these", "they",
        "things", "this", "those", "to", "under", "use", "using", "was", "we",
        "were", "what", "when", "where", "which", "who", "why", "will", "with",
        "would", "you", "your",
    }
)
_NEGATION_TOKENS: frozenset[str] = frozenset(
    {"not", "no", "never", "without", "blank", "empty", "unfilled", "none"}
)


_FOLLOWUP_QUERY_RE = re.compile(
    r"^\s*(?:please\s+)?(?:"
    r"(?:tell\s+me|explain|share|give\s+me|show\s+me)\s+(?:more|details?|examples?|about)"
    r"(?:\s+(?:about|on|for|of)\s+(?:it|that|this|them|those|these|the\s+same|this\s+one|that\s+one))?"
    r"|(?:what|how)\s+about\s+(?:it|that|this|them|those|these|that\s+one|this\s+one|the\s+(?:first|second|third|last|next|previous)(?:\s+one)?)"
    r"|(?:elaborate|expand|continue|go\s+deeper|dig\s+deeper|more\s+details?|tell\s+me\s+more|what\s+else)"
    r"(?:\s+(?:on|about)\s+(?:it|that|this|them|those|these))?"
    r"|(?:why|how\s+so|can\s+you\s+explain\s+(?:it|that|this|them|more))"
    r")[?!.\s]*$"
    r"|\b(?:about\s+it|more\s+about\s+it|more\s+about\s+that|more\s+about\s+this|more\s+on\s+that|about\s+that\s+one)\b",
    flags=re.IGNORECASE,
)


def is_followup_query(query: str) -> bool:
    """Return True when a turn relies on prior conversation turns to resolve pronouns/subject."""
    raw = (query or "").strip()
    if not raw or len(raw) > 120:
        return False
    return bool(_FOLLOWUP_QUERY_RE.search(raw))


def _format_prior_citation_summary(turn: Mapping[str, Any]) -> str:
    """Render compact source titles/headings from a prior assistant turn's citations."""
    raw_cites = turn.get("citations")
    if not isinstance(raw_cites, Sequence) or isinstance(raw_cites, (str, bytes)):
        return ""
    labels: list[str] = []
    seen: set[str] = set()
    for cite in raw_cites:
        if not isinstance(cite, Mapping):
            continue
        title = str(cite.get("title") or cite.get("document_title") or "").strip()
        heading = str(cite.get("section_heading") or cite.get("heading_display") or "").strip()
        if not heading and isinstance(cite.get("section_heading_path"), (list, tuple)):
            heading = " > ".join(str(p).strip() for p in cite["section_heading_path"] if str(p).strip())
        part = f"{title} — {heading}" if (title and heading and heading != title) else (heading or title)
        if part and part.casefold() not in seen:
            seen.add(part.casefold())
            labels.append(part)
    return "; ".join(labels[:6])


def extract_prior_context(
    history: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Extract latest grounded user query, citation anchors, and personal scope from history."""
    prior_user_query = ""
    prior_item_ids: list[str] = []
    prior_section_ids: list[str] = []
    prior_heading_paths: list[str] = []
    prior_titles: list[str] = []
    prior_is_personal = False
    saw_prior_assistant = False

    for turn in reversed(history[-10:]):
        if not isinstance(turn, Mapping):
            continue
        role = str(turn.get("role") or "").strip().lower()
        content = str(turn.get("content") or "").strip()
        if role == "assistant" and not saw_prior_assistant:
            saw_prior_assistant = True
            raw_cites = turn.get("citations")
            if isinstance(raw_cites, Sequence) and not isinstance(raw_cites, (str, bytes)):
                for cite in raw_cites:
                    if not isinstance(cite, Mapping) or cite.get("source_unavailable") is True:
                        continue
                    iid = str(cite.get("item_id") or "").strip()
                    if iid and iid not in prior_item_ids:
                        prior_item_ids.append(iid)
                    sid = str(cite.get("section_id") or "").strip()
                    if sid and sid not in prior_section_ids:
                        prior_section_ids.append(sid)
                    title = str(cite.get("title") or cite.get("document_title") or "").strip()
                    if title and title not in prior_titles:
                        prior_titles.append(title)
                    hp = cite.get("section_heading_path")
                    heading_str = ""
                    if isinstance(hp, (list, tuple)):
                        segs = [str(s).strip() for s in hp if str(s).strip()]
                        heading_str = " > ".join(segs)
                    if not heading_str:
                        heading_str = str(
                            cite.get("section_heading") or cite.get("heading_display") or ""
                        ).strip()
                    if heading_str and heading_str not in prior_heading_paths:
                        prior_heading_paths.append(heading_str)
            meta = turn.get("retrieval_metadata")
            if isinstance(meta, Mapping):
                if meta.get("knowledge_status") in {"supported", "partial"}:
                    prior_is_personal = True
        elif role == "user" and content and not prior_user_query:
            if not is_followup_query(content) and not _UNRESOLVED_DEMONSTRATIVE_RE.match(content):
                prior_user_query = content
                if is_personal_scope_question(content):
                    prior_is_personal = True
                break

    if prior_item_ids or prior_section_ids or prior_heading_paths:
        prior_is_personal = True

    return {
        "prior_user_query": prior_user_query,
        "prior_item_ids": prior_item_ids[:6],
        "prior_section_ids": prior_section_ids[:6],
        "prior_heading_paths": prior_heading_paths[:6],
        "prior_titles": prior_titles[:6],
        "prior_is_personal": prior_is_personal,
    }


@dataclass(slots=True, frozen=True)
class AnalyzedQuery:
    """Deterministic analysis output driving knowledge-first retrieval and answer policy."""

    direct_intent: DirectIntent
    original_query: str
    search_query: str
    is_personal_question: bool = False
    general_knowledge_permitted: bool = False
    operation: QueryOperation = "lookup"
    needs_complete_section: bool = False
    subquestions: list[str] = field(default_factory=list)
    exact_terms: list[str] = field(default_factory=list)
    content_tokens: list[str] = field(default_factory=list)
    retrieval_variants: list[str] = field(default_factory=list)
    ordinal_spec: dict[str, int] | None = None
    subset_spec: dict[str, Any] | None = None
    direct_reply: str | None = None
    proposed_save_text: str | None = None
    clarification_question: str | None = None
    is_followup: bool = False
    needs_llm_rewrite: bool = False
    prior_item_ids: list[str] = field(default_factory=list)
    prior_section_ids: list[str] = field(default_factory=list)
    prior_heading_paths: list[str] = field(default_factory=list)


def _parse_count_token(raw: str) -> int:
    low = raw.strip().lower()
    if low.isdigit():
        return int(low)
    return _NUMBER_WORDS.get(low, 0)


def has_explicit_general_knowledge_permission(query: str) -> bool:
    """Detect unambiguous current-message permission outside quoted text ONLY."""
    if not query or not query.strip():
        return False
    # Strip quoted spans so quoted examples never grant fallback permission.
    unquoted = _QUOTED_SEGMENT_RE.sub(" ", query)
    return bool(_GENERAL_KNOWLEDGE_PERMISSION_RE.search(unquoted))


def is_personal_scope_question(query: str) -> bool:
    """Return True when the question asks about the user's own notes, plans, or history."""
    if not query or not query.strip():
        return False
    return bool(_PERSONAL_SCOPE_RE.search(query))


def strip_leading_greeting(query: str) -> str:
    """Remove a leading greeting prefix ('Hi, ...') while keeping the substantive question."""
    cleaned = (query or "").strip()
    stripped = _LEADING_GREETING_RE.sub("", cleaned, count=1).strip()
    return stripped if len(stripped) >= 3 else cleaned


def extract_content_tokens(text: str) -> list[str]:
    """Extract normalized content + negation tokens preserving technical symbols like 1:1."""
    seen: set[str] = set()
    tokens: list[str] = []
    for match in _WORD_TOKEN_RE.finditer(text or ""):
        raw = match.group(0).strip(".,;:!?")
        if not raw:
            continue
        low = raw.casefold()
        if low in _STOPWORDS and low not in _NEGATION_TOKENS:
            continue
        if len(low) < 2 and low not in {"1", "2", "3", "4", "5", "6"}:
            continue
        if low not in seen:
            seen.add(low)
            tokens.append(raw)
    return tokens


def _extract_quoted_and_arrow_terms(text: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        cleaned = val.strip(" \t\r\n.,?!;:\"'`“”")
        if cleaned and cleaned.casefold() not in seen:
            seen.add(cleaned.casefold())
            terms.append(cleaned)

    for m in _QUOTED_SEGMENT_RE.finditer(text or ""):
        inner = m.group(0)[1:-1].strip()
        if inner:
            _add(inner)

    for m in _ARROW_PATH_RE.finditer(text or ""):
        _add(m.group(1))
        _add(m.group(2))
        _add(f"{m.group(1).strip()} > {m.group(2).strip()}")

    for ident in extract_identifiers(text or ""):
        _add(ident)

    return terms


def _split_subquestions(search_query: str) -> tuple[list[str], QueryOperation]:
    """Deterministically decompose multi-part, comparison, or composite questions."""
    cleaned = search_query.strip()

    # 1. Explicit multi-clause composite ("Across my notes, what is A, what is B, ..., and which E?")
    clause_starts = list(
        re.finditer(
            r"(?:^|,\s*(?:and\s+)?|\band\s+)(?=(?:what|which|how\s+many|where|who)\b)",
            cleaned,
            flags=re.IGNORECASE,
        )
    )
    if len(clause_starts) >= 3:
        parts: list[str] = []
        for idx, m in enumerate(clause_starts):
            start = m.end()
            end = clause_starts[idx + 1].start() if idx + 1 < len(clause_starts) else len(cleaned)
            piece = cleaned[start:end].strip(" ,;?.!")
            if piece and len(piece) >= 6:
                parts.append(piece)
        if len(parts) >= 3:
            return parts[:6], "composite"

    # 2. Role-attributed distinct subset ("Give three skills I listed for X and three different skills I listed for Y")
    m_role = _ROLE_SUBSET_RE.search(cleaned)
    if m_role:
        target_a = m_role.group(2).strip(" ,.?")
        target_b = m_role.group(4).strip(" ,.?")
        return [target_a, target_b], "role_subset"

    # 3. Prose template comparison (e.g., cold-mail templates)
    if _PROSE_COMPARE_CUE_RE.search(cleaned):
        return [cleaned], "prose_compare"

    # 4. Two-section combine ("Combine my saved X and Y into a complete study checklist...")
    if _COMBINE_CUE_RE.search(cleaned):
        m_comb = re.search(
            r"combine\s+(?:my\s+)?(?:saved\s+)?(.+?)\s+and\s+(.+?)(?:\s+into\b|\.|,|$)",
            cleaned,
            flags=re.IGNORECASE,
        )
        if m_comb:
            return [m_comb.group(1).strip(), m_comb.group(2).strip()], "combine_lists"

    # 5. Two-section set comparison ("both my X and Y lists...", "Compare my two startup tool lists...")
    if _SET_COMPARE_CUE_RE.search(cleaned):
        m_both = re.search(
            r"both\s+(?:my\s+)?(.+?)\s+and\s+(.+?)\s+lists?\b",
            cleaned,
            flags=re.IGNORECASE,
        )
        if m_both:
            return [m_both.group(1).strip(), m_both.group(2).strip()], "set_compare"
        m_comp = re.search(
            r"compare\s+(?:my\s+)?two\s+(.+?)\s+lists?\b",
            cleaned,
            flags=re.IGNORECASE,
        )
        if m_comp:
            first_label = m_comp.group(1).strip()
            m_later = re.search(
                r"\blater\s+([A-Za-z0-9][A-Za-z0-9 _-]{1,40}?)\s+(?:tool\s+)?list\b",
                cleaned,
                flags=re.IGNORECASE,
            )
            if m_later:
                second_label = m_later.group(1).strip()
                return [first_label, second_label], "set_compare"
            return [first_label], "set_compare"
        return [cleaned], "set_compare"

    # 6. Ordinal slice ("first three and final two")
    if _FIRST_N_RE.search(cleaned) or _LAST_N_RE.search(cleaned):
        return [cleaned], "ordinal_slice"

    # 7. Paired lookup for explicitly listed named items ("for A, B, and C")
    m_for_list = re.search(
        r"\bfor\s+([A-Z][^,?]+),\s*([A-Z][^,?]+),?\s+and\s+([A-Z][^?]+)",
        cleaned,
    )
    if m_for_list:
        return [cleaned], "paired_lookup"

    # 8. Status check (struck-through / blank slot)
    if _STATUS_CUE_RE.search(cleaned):
        return [cleaned], "status_check"

    # 9. Link-only exact lookup
    if _LINK_CUE_RE.search(cleaned):
        return [cleaned], "link_check"

    # 10. Count
    if _COUNT_CUE_RE.search(cleaned):
        return [cleaned], "count"

    # 11. Exhaustive list
    if _EXHAUSTIVE_CUE_RE.search(cleaned):
        return [cleaned], "exhaustive_list"

    return [cleaned], "lookup"


def analyze_query(
    query: str,
    *,
    history: Sequence[Mapping[str, Any]] = (),
    allow_general_knowledge: bool = False,
) -> AnalyzedQuery:
    """Deterministically route and plan a chat turn without any LLM call."""
    from app.rag.dispatcher import (
        _UPLOAD_FILE_REQUEST_REPLY,
        is_no_file_upload_request,
        match_deterministic_intent,
    )

    raw = (query or "").strip()
    if not raw:
        return AnalyzedQuery(
            direct_intent="clarification",
            original_query="",
            search_query="",
            clarification_question="Please enter a question or note.",
        )

    # 1. Exact standalone greetings/thanks and /upload command
    det = match_deterministic_intent(raw)
    if det is not None:
        intent_enum, _mode, reply_text = det
        if intent_enum.value == "greeting":
            return AnalyzedQuery(
                direct_intent="greeting",
                original_query=raw,
                search_query=raw,
                direct_reply=reply_text,
            )
        return AnalyzedQuery(
            direct_intent="upload_guidance",
            original_query=raw,
            search_query=raw,
            direct_reply=reply_text,
        )

    # 2. No-file upload request ("Upload my report")
    if is_no_file_upload_request(raw):
        return AnalyzedQuery(
            direct_intent="upload_guidance",
            original_query=raw,
            search_query=raw,
            direct_reply=_UPLOAD_FILE_REQUEST_REPLY,
        )

    # 3. Explicit save-to-memory vs mixed save+query clarification
    m_save = _EXPLICIT_SAVE_RE.match(raw)
    if m_save:
        proposed = m_save.group(1).strip()
        if _MIXED_QUERY_CUE_RE.search(raw):
            return AnalyzedQuery(
                direct_intent="clarification",
                original_query=raw,
                search_query=raw,
                clarification_question=(
                    "Would you like me to save this as a new note for review, "
                    "or search your existing notes to check for conflicts first?"
                ),
            )
        if proposed:
            return AnalyzedQuery(
                direct_intent="save_proposal",
                original_query=raw,
                search_query=raw,
                proposed_save_text=proposed[:4000],
            )

    # 4. Empty-history unresolved demonstrative ("What about that one?")
    if not history and _UNRESOLVED_DEMONSTRATIVE_RE.match(raw):
        return AnalyzedQuery(
            direct_intent="clarification",
            original_query=raw,
            search_query=raw,
            clarification_question=(
                "Could you specify which note, topic, or item you are referring to?"
            ),
        )

    # 5. Every substantive turn searches saved knowledge FIRST!
    search_query = strip_leading_greeting(raw)
    explicit_current_perm = has_explicit_general_knowledge_permission(raw)

    # Strip the explicit fallback permission clause (including conditional "if it is not in my notes")
    # before checking personal scope & retrieval terms, so permission wording neither pollutes
    # search nor misclassifies a general question as a personal question.
    clean_for_search = _GENERAL_KNOWLEDGE_PERMISSION_RE.sub("", search_query).strip(" ,;.?")
    if not clean_for_search:
        clean_for_search = search_query

    personal = is_personal_scope_question(clean_for_search)
    followup = bool(history) and (
        is_followup_query(clean_for_search)
        or bool(_UNRESOLVED_DEMONSTRATIVE_RE.match(clean_for_search))
    )
    prior_item_ids: list[str] = []
    prior_section_ids: list[str] = []
    prior_heading_paths: list[str] = []
    needs_llm_rewrite = False

    if followup:
        prior_ctx = extract_prior_context(history)
        prior_item_ids = list(prior_ctx["prior_item_ids"])
        prior_section_ids = list(prior_ctx["prior_section_ids"])
        prior_heading_paths = list(prior_ctx["prior_heading_paths"])
        personal = personal or bool(prior_ctx["prior_is_personal"])

        anchor_parts: list[str] = []
        for hp in prior_heading_paths[:3]:
            leaf = hp.split(">")[-1].strip()
            if leaf and leaf.casefold() not in {p.casefold() for p in anchor_parts}:
                anchor_parts.append(leaf)
        for title in prior_ctx["prior_titles"][:2]:
            if title and title.casefold() not in {p.casefold() for p in anchor_parts}:
                anchor_parts.append(title)
        prior_user_q = str(prior_ctx["prior_user_query"] or "").strip()
        if prior_user_q:
            prior_user_tokens = extract_content_tokens(strip_leading_greeting(prior_user_q))
            for tok in prior_user_tokens:
                if tok.casefold() not in " ".join(anchor_parts).casefold():
                    anchor_parts.append(tok)
        followup_own_tokens = extract_content_tokens(clean_for_search)
        for tok in followup_own_tokens:
            if tok.casefold() not in " ".join(anchor_parts).casefold():
                anchor_parts.append(tok)

        if anchor_parts:
            clean_for_search = " ".join(anchor_parts)
        else:
            needs_llm_rewrite = True
        if not prior_item_ids and not prior_section_ids and not prior_heading_paths:
            needs_llm_rewrite = True

    gk_permitted = (not personal) and (bool(allow_general_knowledge) or explicit_current_perm)

    subquestions, operation = _split_subquestions(clean_for_search)
    exact_terms = _extract_quoted_and_arrow_terms(clean_for_search)
    content_tokens = extract_content_tokens(clean_for_search)

    ordinal_spec: dict[str, int] | None = None
    if operation == "ordinal_slice":
        spec: dict[str, int] = {}
        m_first = _FIRST_N_RE.search(clean_for_search)
        if m_first:
            spec["first"] = _parse_count_token(m_first.group(1))
        m_last = _LAST_N_RE.search(clean_for_search)
        if m_last:
            spec["last"] = _parse_count_token(m_last.group(1))
        if spec:
            ordinal_spec = spec

    subset_spec: dict[str, Any] | None = None
    if operation == "role_subset":
        m_role = _ROLE_SUBSET_RE.search(clean_for_search)
        if m_role:
            subset_spec = {
                "count_a": _parse_count_token(m_role.group(1)) or 3,
                "label_a": m_role.group(2).strip(" ,.?"),
                "count_b": _parse_count_token(m_role.group(3)) or 3,
                "label_b": m_role.group(4).strip(" ,.?"),
            }

    needs_complete_section = operation in {
        "exhaustive_list",
        "count",
        "ordinal_slice",
        "status_check",
        "link_check",
        "paired_lookup",
        "set_compare",
        "role_subset",
        "combine_lists",
        "prose_compare",
        "composite",
    }

    # Bounded retrieval variants (<= 4) preserving original wording, exact terms, and content words
    variants: list[str] = []
    seen_v: set[str] = set()
    for cand in (
        clean_for_search,
        " ".join(content_tokens),
        " ".join(exact_terms),
        raw,
    ):
        c = " ".join((cand or "").split()).strip()
        if c and c.casefold() not in seen_v:
            seen_v.add(c.casefold())
            variants.append(c)
        if len(variants) >= 4:
            break

    return AnalyzedQuery(
        direct_intent="knowledge_search",
        original_query=raw,
        search_query=clean_for_search,
        is_personal_question=personal,
        general_knowledge_permitted=gk_permitted,
        operation=operation,
        needs_complete_section=needs_complete_section,
        subquestions=subquestions,
        exact_terms=exact_terms,
        content_tokens=content_tokens,
        retrieval_variants=variants,
        ordinal_spec=ordinal_spec,
        subset_spec=subset_spec,
        is_followup=followup,
        needs_llm_rewrite=needs_llm_rewrite,
        prior_item_ids=prior_item_ids,
        prior_section_ids=prior_section_ids,
        prior_heading_paths=prior_heading_paths,
    )
