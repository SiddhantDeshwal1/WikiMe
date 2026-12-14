"""Typed SSE clarification payloads and loop-safe continuation helpers.

Implements Stage 7.1/7.2 supporting contracts for P07.S2.T1, P07.S2.T2, and P07.S2.T3:
- Strict Pydantic clarification event payload (`ClarificationPayload`).
- Deterministic SSE event builders for `clarification` and terminal `done` frames.
- History inspection helpers for safe continuation without repeat-clarification loops.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import ConfigDict, Field, field_validator
from wikime_db.contracts import StrictContractModel

MAX_CLARIFICATION_REQUEST_ID_LENGTH = 128
MAX_CLARIFICATION_OPTIONS = 4
DEFAULT_CLARIFICATION_PROMPT_VERSION = "query_planner_v1"
CLARIFICATION_FINISH_REASON = "clarification"
CLARIFICATION_INTERACTION_KIND = "clarification"
_MAX_PRIOR_QUESTION_CHARS = 500


def generate_clarification_request_id(request_id: str | None = None) -> str:
    """Return a trimmed caller request_id or generate a fresh UUID4 string."""
    if request_id is not None:
        if not isinstance(request_id, str):
            raise TypeError("request_id must be a string or None.")
        trimmed = request_id.strip()
        if trimmed:
            if len(trimmed) > MAX_CLARIFICATION_REQUEST_ID_LENGTH:
                raise ValueError(
                    f"request_id must be at most {MAX_CLARIFICATION_REQUEST_ID_LENGTH} characters."
                )
            return trimmed
    return str(uuid.uuid4())


def _normalize_options(options: Sequence[str] | None) -> list[str] | None:
    """Trim, deduplicate, and bound clarification options to at most four items."""
    if options is None:
        return None
    if isinstance(options, (str, bytes)) or not isinstance(options, Sequence):
        raise TypeError("options must be a sequence of strings or None.")

    normalized: list[str] = []
    seen: set[str] = set()
    for raw_option in options:
        if not isinstance(raw_option, str):
            raise TypeError("Each clarification option must be a string.")
        cleaned = raw_option.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        normalized.append(cleaned)
        if len(normalized) >= MAX_CLARIFICATION_OPTIONS:
            break

    return normalized or None


class ClarificationPayload(StrictContractModel):
    """Strict SSE payload for `event: clarification` ({request_id, question, options?})."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    request_id: str = Field(
        default_factory=generate_clarification_request_id,
        min_length=1,
        max_length=MAX_CLARIFICATION_REQUEST_ID_LENGTH,
    )
    question: str = Field(..., min_length=1)
    options: list[str] | None = None

    @field_validator("request_id", mode="after")
    @classmethod
    def _validate_request_id(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("request_id must not be empty or whitespace-only.")
        if len(trimmed) > MAX_CLARIFICATION_REQUEST_ID_LENGTH:
            raise ValueError(
                f"request_id must be at most {MAX_CLARIFICATION_REQUEST_ID_LENGTH} characters."
            )
        return trimmed

    @field_validator("question", mode="after")
    @classmethod
    def _validate_question(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("question must not be empty or whitespace-only.")
        return trimmed

    @field_validator("options", mode="after")
    @classmethod
    def _validate_options(cls, value: list[str] | None) -> list[str] | None:
        return _normalize_options(value)


def build_clarification_event_data(
    question: str,
    options: Sequence[str] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Build and validate SSE `clarification` event data (`{request_id, question, options?}`)."""
    resolved_request_id = generate_clarification_request_id(request_id)
    payload = ClarificationPayload(
        request_id=resolved_request_id,
        question=question,
        options=list(options) if options is not None and not isinstance(options, (str, bytes)) else options,
    )
    return payload.model_dump(exclude_none=True)


def build_clarification_done_data(
    *,
    condensed_query: str | None = None,
    prompt_version: str = DEFAULT_CLARIFICATION_PROMPT_VERSION,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Build terminal SSE `done` event data for a clarification turn."""
    cleaned_prompt_version = (
        prompt_version.strip() if isinstance(prompt_version, str) else ""
    ) or DEFAULT_CLARIFICATION_PROMPT_VERSION

    cleaned_request_id: str | None = None
    if request_id is not None:
        if not isinstance(request_id, str):
            raise TypeError("request_id must be a string or None.")
        trimmed_request_id = request_id.strip()
        if trimmed_request_id:
            if len(trimmed_request_id) > MAX_CLARIFICATION_REQUEST_ID_LENGTH:
                raise ValueError(
                    f"request_id must be at most {MAX_CLARIFICATION_REQUEST_ID_LENGTH} characters."
                )
            cleaned_request_id = trimmed_request_id

    retrieval_metadata: dict[str, Any] = {
        "interaction_kind": CLARIFICATION_INTERACTION_KIND,
        "prompt_version": cleaned_prompt_version,
    }
    if cleaned_request_id is not None:
        retrieval_metadata["request_id"] = cleaned_request_id

    done_data: dict[str, Any] = {
        "finish_reason": CLARIFICATION_FINISH_REASON,
        "retrieved_count": 0,
        "citation_count": 0,
        "retrieval_metadata": retrieval_metadata,
    }
    if isinstance(condensed_query, str) and condensed_query.strip():
        done_data["condensed_query"] = condensed_query.strip()
    if cleaned_request_id is not None:
        done_data["request_id"] = cleaned_request_id

    return done_data


def _is_clarification_marker(mapping: Mapping[str, Any]) -> bool:
    interaction_kind = mapping.get("interaction_kind")
    if (
        isinstance(interaction_kind, str)
        and interaction_kind.strip().lower() == CLARIFICATION_INTERACTION_KIND
    ):
        return True

    if mapping.get("clarification") is True:
        return True

    for key in ("finish_reason", "status"):
        val = mapping.get(key)
        if isinstance(val, str) and val.strip().lower() == CLARIFICATION_FINISH_REASON:
            return True

    return False


def _is_clarification_assistant_turn(turn: Any) -> bool:
    if not isinstance(turn, Mapping):
        return False

    role = turn.get("role")
    if not isinstance(role, str) or role.strip().lower() != "assistant":
        return False

    if _is_clarification_marker(turn):
        return True

    for meta_key in ("retrieval_metadata", "metadata"):
        nested = turn.get(meta_key)
        if isinstance(nested, Mapping) and _is_clarification_marker(nested):
            return True

    return False


def _find_most_recent_assistant_turn(
    history: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    if not history or isinstance(history, (str, bytes)) or not isinstance(history, Sequence):
        return None

    for turn in reversed(history):
        if not isinstance(turn, Mapping):
            continue
        role = turn.get("role")
        if not isinstance(role, str):
            continue
        if role.strip().lower() == "assistant":
            return turn

    return None


def should_suppress_repeat_clarification(
    history: Sequence[Mapping[str, Any]],
    *,
    max_consecutive_clarifications: int = 1,
) -> bool:
    """Return True when prior consecutive clarification turns reach the loop limit."""
    if max_consecutive_clarifications <= 0:
        return True
    if not history or isinstance(history, (str, bytes)) or not isinstance(history, Sequence):
        return False

    consecutive_clarifications = 0
    for turn in reversed(history):
        if not isinstance(turn, Mapping):
            continue
        role = turn.get("role")
        if not isinstance(role, str):
            continue
        normalized_role = role.strip().lower()
        if normalized_role == "user":
            continue
        if normalized_role == "assistant":
            if _is_clarification_assistant_turn(turn):
                consecutive_clarifications += 1
                if consecutive_clarifications >= max_consecutive_clarifications:
                    return True
            else:
                break

    return False


def extract_prior_clarification_context(
    history: Sequence[Mapping[str, Any]],
) -> str | None:
    """Return a clean non-factual label if the latest assistant turn was a clarification."""
    latest_assistant = _find_most_recent_assistant_turn(history)
    if latest_assistant is None or not _is_clarification_assistant_turn(latest_assistant):
        return None

    raw_question = latest_assistant.get("content")
    if not isinstance(raw_question, str) or not raw_question.strip():
        raw_question = latest_assistant.get("question")

    question_text = (
        " ".join(raw_question.strip().split())[:_MAX_PRIOR_QUESTION_CHARS]
        if isinstance(raw_question, str) and raw_question.strip()
        else ""
    )

    raw_options = latest_assistant.get("options")
    if raw_options is None:
        for meta_key in ("retrieval_metadata", "metadata"):
            nested = latest_assistant.get(meta_key)
            if isinstance(nested, Mapping) and nested.get("options") is not None:
                raw_options = nested.get("options")
                break

    normalized_options: list[str] | None = None
    if isinstance(raw_options, Sequence) and not isinstance(raw_options, (str, bytes)):
        cleaned_opts: list[str] = []
        for item in raw_options:
            if isinstance(item, str) and item.strip():
                cleaned_opts.append(item.strip())
            if len(cleaned_opts) >= MAX_CLARIFICATION_OPTIONS:
                break
        normalized_options = cleaned_opts or None

    if question_text:
        label = f"Prior clarification question (not a verified answer): {question_text}"
    else:
        label = "Prior assistant turn requested clarification (not a verified answer)."

    if normalized_options:
        label = f"{label} [options: {', '.join(normalized_options)}]"

    return label
