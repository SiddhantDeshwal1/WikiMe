"""Unit tests for Stage 7.1/7.2 SSE clarification payloads and loop-safe continuation."""

from __future__ import annotations

import copy
import json
import uuid

import pytest
from app.rag.clarification import (
    CLARIFICATION_FINISH_REASON,
    CLARIFICATION_INTERACTION_KIND,
    ClarificationPayload,
    build_clarification_done_data,
    build_clarification_event_data,
    extract_prior_clarification_context,
    generate_clarification_request_id,
    should_suppress_repeat_clarification,
)
from app.rag.pipeline import RagEvent
from pydantic import ValidationError


def test_generate_clarification_request_id_preserves_caller_or_generates_uuid4() -> None:
    generated = generate_clarification_request_id()
    parsed = uuid.UUID(generated)
    assert parsed.version == 4

    assert generate_clarification_request_id("  req-123  ") == "req-123"

    blank_fallback = generate_clarification_request_id("   ")
    assert uuid.UUID(blank_fallback).version == 4

    with pytest.raises(ValueError, match="128"):
        generate_clarification_request_id("x" * 129)


def test_clarification_payload_validation_and_option_normalization() -> None:
    payload = ClarificationPayload(
        request_id="  req-42 ",
        question="  Which deployment environment did you mean?  ",
        options=[
            " Staging ",
            "Staging",
            "  ",
            "",
            "Production",
            "Preview",
            "Local",
            "QA",
        ],
    )
    assert payload.request_id == "req-42"
    assert payload.question == "Which deployment environment did you mean?"
    assert payload.options == ["Staging", "Production", "Preview", "Local"]

    empty_opts = ClarificationPayload(
        request_id="req-empty-opts",
        question="Which project?",
        options=["", "   \t\n "],
    )
    assert empty_opts.options is None

    with pytest.raises(ValidationError):
        ClarificationPayload(request_id="req-1", question="   ")

    with pytest.raises(ValidationError):
        ClarificationPayload(request_id="   ", question="Which project?")

    with pytest.raises(ValidationError):
        ClarificationPayload(request_id="x" * 129, question="Which project?")

    with pytest.raises(ValidationError):
        ClarificationPayload(
            request_id="req-1",
            question="Which project?",
            extra_field="forbidden",  # type: ignore[call-arg]
        )

    with pytest.raises(ValidationError):
        ClarificationPayload(
            request_id="req-1",
            question="Which project?",
            options="Staging",  # type: ignore[arg-type]
        )


def test_build_clarification_event_data_schema_with_and_without_options() -> None:
    without_options = build_clarification_event_data(
        "  Do you mean Project Alpha or Project Beta? ",
    )
    assert set(without_options.keys()) == {"request_id", "question"}
    assert uuid.UUID(without_options["request_id"]).version == 4
    assert without_options["question"] == "Do you mean Project Alpha or Project Beta?"

    with_blank_options = build_clarification_event_data(
        "Which quarter?",
        options=["", "  "],
        request_id="req-q1",
    )
    assert with_blank_options == {
        "request_id": "req-q1",
        "question": "Which quarter?",
    }

    with_options = build_clarification_event_data(
        "Which environment?",
        options=[" Prod ", "Prod", "Staging", "Dev", "Sandbox", "Extra"],
        request_id="req-env-1",
    )
    assert with_options == {
        "request_id": "req-env-1",
        "question": "Which environment?",
        "options": ["Prod", "Staging", "Dev", "Sandbox"],
    }

    sse_frame = RagEvent("clarification", with_options).to_sse()
    assert sse_frame.startswith("event: clarification\ndata: ")
    decoded = json.loads(sse_frame.split("data: ", 1)[1].strip())
    assert decoded == with_options

    with pytest.raises(ValidationError):
        build_clarification_event_data("   ")


def test_build_clarification_done_data_contract() -> None:
    minimal = build_clarification_done_data()
    assert minimal["finish_reason"] == CLARIFICATION_FINISH_REASON
    assert minimal["retrieved_count"] == 0
    assert minimal["citation_count"] == 0
    assert minimal["retrieval_metadata"] == {
        "interaction_kind": CLARIFICATION_INTERACTION_KIND,
        "prompt_version": "query_planner_v1",
    }
    assert "request_id" not in minimal
    assert "condensed_query" not in minimal

    detailed = build_clarification_done_data(
        condensed_query="  deploy status for service  ",
        prompt_version="query_planner_v2",
        request_id=" req-done-99 ",
    )
    assert detailed == {
        "finish_reason": "clarification",
        "retrieved_count": 0,
        "citation_count": 0,
        "condensed_query": "deploy status for service",
        "request_id": "req-done-99",
        "retrieval_metadata": {
            "interaction_kind": "clarification",
            "prompt_version": "query_planner_v2",
            "request_id": "req-done-99",
        },
    }

    sse_frame = RagEvent("done", detailed).to_sse()
    assert sse_frame.startswith("event: done\ndata: ")
    assert json.loads(sse_frame.split("data: ", 1)[1].strip()) == detailed


def test_should_suppress_repeat_clarification_prevents_loops() -> None:
    assert should_suppress_repeat_clarification([]) is False

    normal_history = [
        {"role": "user", "content": "What is my database host?"},
        {"role": "assistant", "content": "Your database host is db.internal."},
    ]
    assert should_suppress_repeat_clarification(normal_history) is False

    # Top-level interaction_kind marker
    after_interaction_kind = [
        {"role": "user", "content": "What is the deadline?"},
        {
            "role": "assistant",
            "content": "Do you mean Alpha or Beta?",
            "interaction_kind": "clarification",
        },
    ]
    assert should_suppress_repeat_clarification(after_interaction_kind) is True

    # Followed by the user's clarification reply
    with_user_followup = [
        *after_interaction_kind,
        {"role": "user", "content": "Alpha"},
    ]
    assert should_suppress_repeat_clarification(with_user_followup) is True

    # Boolean clarification=True marker (top-level and nested retrieval_metadata)
    with_bool_flag = [
        {"role": "user", "content": "Check my notes"},
        {"role": "assistant", "content": "Which topic?", "clarification": True},
    ]
    assert should_suppress_repeat_clarification(with_bool_flag) is True

    with_nested_metadata = [
        {"role": "user", "content": "Check my notes"},
        {
            "role": "assistant",
            "content": "Which topic?",
            "retrieval_metadata": {"interaction_kind": "clarification"},
        },
    ]
    assert should_suppress_repeat_clarification(with_nested_metadata) is True

    # A normal assistant answer resets the consecutive clarification streak
    resolved_then_new_query = [
        *after_interaction_kind,
        {"role": "user", "content": "Alpha"},
        {"role": "assistant", "content": "Alpha deadline is May 10."},
        {"role": "user", "content": "What about the budget?"},
    ]
    assert should_suppress_repeat_clarification(resolved_then_new_query) is False

    # User turn falsely marked clarification=True must not count as assistant clarification
    user_marked_clarification = [
        {"role": "user", "content": "clarification", "clarification": True},
    ]
    assert should_suppress_repeat_clarification(user_marked_clarification) is False

    # Multi-turn limit parameter
    assert (
        should_suppress_repeat_clarification(
            after_interaction_kind,
            max_consecutive_clarifications=2,
        )
        is False
    )
    two_clarifications = [
        *after_interaction_kind,
        {"role": "user", "content": "The second one"},
        {"role": "assistant", "content": "Staging or Prod?", "clarification": True},
    ]
    assert (
        should_suppress_repeat_clarification(
            two_clarifications,
            max_consecutive_clarifications=2,
        )
        is True
    )
    assert (
        should_suppress_repeat_clarification(
            normal_history,
            max_consecutive_clarifications=0,
        )
        is True
    )


def test_extract_prior_clarification_context_safe_and_non_mutating() -> None:
    assert extract_prior_clarification_context([]) is None

    normal_history = [
        {"role": "user", "content": "Where are backups stored?"},
        {"role": "assistant", "content": "In OCI Object Storage."},
    ]
    assert extract_prior_clarification_context(normal_history) is None

    clarification_history = [
        {"role": "user", "content": "What is my key?"},
        {
            "role": "assistant",
            "content": "  Which key do you mean?\nChoose one below.  ",
            "options": ["SSH key", "API key"],
            "retrieval_metadata": {"interaction_kind": "clarification"},
        },
        {"role": "user", "content": "SSH key"},
    ]
    snapshot = copy.deepcopy(clarification_history)

    context = extract_prior_clarification_context(clarification_history)
    assert context is not None
    assert "not a verified answer" in context
    assert "Which key do you mean? Choose one below." in context
    assert "SSH key, API key" in context
    assert clarification_history == snapshot

    # Malformed entries must never raise exceptions
    malformed_history: list[object] = [
        None,
        123,
        "invalid-turn",
        {"role": None, "content": 456, "retrieval_metadata": "not-a-dict"},
        {
            "role": "assistant",
            "content": None,
            "clarification": True,
            "retrieval_metadata": ["unexpected-list"],
        },
        {"role": 99, "content": "ignore"},
    ]
    malformed_context = extract_prior_clarification_context(
        malformed_history  # type: ignore[arg-type]
    )
    assert malformed_context is not None
    assert "clarification" in malformed_context.lower()
    assert should_suppress_repeat_clarification(
        malformed_history  # type: ignore[arg-type]
    ) is True

    # Completely malformed non-clarification history returns None safely
    only_garbage: list[object] = [None, "bad", {"role": "assistant", "content": 123}]
    assert extract_prior_clarification_context(only_garbage) is None  # type: ignore[arg-type]
    assert should_suppress_repeat_clarification(only_garbage) is False  # type: ignore[arg-type]
