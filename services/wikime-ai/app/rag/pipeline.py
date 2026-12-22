"""Strictly grounded streaming RAG pipeline emitting typed SSE events."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from app.chunking.chunker import OfflineTiktokenOrFallback, TokenCounter
from app.nvidia.protocols import ChatModel
from app.nvidia.schemas import NvidiaProviderError
from app.rag.clarification import (
    build_clarification_done_data,
    build_clarification_event_data,
    extract_prior_clarification_context,
    should_suppress_repeat_clarification,
)
from app.rag.condenser import QueryCondenser
from app.rag.model_routing import (
    invoke_stream_chat_with_routing,
    normalize_effort,
    normalize_model_profile,
    resolve_answer_model_params,
)
from app.rag.prompts import (
    GROUNDED_ANSWER_SYSTEM_PROMPT,
    NO_ANSWER_MESSAGE,
    SEARCH_LIMITED_MISS_MESSAGE,
    SEARCH_LIMITED_NOTICE,
    escape_evidence_tags,
    format_evidence_passages,
)
from app.rag.query_planner import (
    QueryPlanner,
    QueryPlannerProviderError,
    QueryPlanResult,
)
from app.rag.retriever import HybridRetriever, RetrievedPassage

if TYPE_CHECKING:
    from app.rag.v2_pipeline import V2RagPipeline

logger = logging.getLogger(__name__)

_CITATION_LABEL_RE = re.compile(r"\[E(\d+)\]")


@dataclass(slots=True, frozen=True)
class RagEvent:
    """Single typed event emitted by RagPipeline.stream."""

    event: str
    data: dict[str, Any]

    def to_sse(self) -> str:
        """Format event as an SSE wire frame."""
        import json

        payload = json.dumps(self.data, ensure_ascii=False)
        return f"event: {self.event}\ndata: {payload}\n\n"


def _error_payload_from_exception(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, NvidiaProviderError):
        return {
            "code": exc.code,
            "message": exc.message,
            "retryable": bool(exc.retryable),
        }
    return {
        "code": "RAG_INTERNAL_ERROR",
        "message": f"Retrieval or generation failed ({exc.__class__.__name__}).",
        "retryable": True,
    }


def _resolve_citations(
    answer_text: str,
    passages: Sequence[RetrievedPassage],
) -> list[dict[str, Any]]:
    """Resolve inline [E1]..[Ek] citations strictly to verified PG passages."""
    if not passages:
        return []

    seen_indices: set[int] = set()
    citations: list[dict[str, Any]] = []
    for match in _CITATION_LABEL_RE.finditer(answer_text):
        idx = int(match.group(1))
        if 1 <= idx <= len(passages) and idx not in seen_indices:
            seen_indices.add(idx)
            citations.append(passages[idx - 1].to_citation_dict(f"E{idx}"))

    if citations:
        return citations

    # Fallback when model answered from context without emitting literal [E#] tags
    return [
        passage.to_citation_dict(f"E{idx}")
        for idx, passage in enumerate(passages, start=1)
        if not passage.is_adjacent
    ] or [passages[0].to_citation_dict("E1")]


def _estimate_messages_tokens(
    token_counter: TokenCounter,
    messages: Sequence[Mapping[str, Any]],
) -> int:
    total = 0
    for msg in messages:
        content = str(msg.get("content") or "")
        if content:
            total += token_counter.count_tokens(content)
        total += 4
    return max(1, total)


def _resolve_stream_usage(
    *,
    upstream_usage: Any,
    token_counter: TokenCounter,
    messages: Sequence[Mapping[str, Any]],
    completion_text: str,
) -> dict[str, int]:
    if isinstance(upstream_usage, Mapping):
        prompt_raw = int(upstream_usage.get("prompt_tokens") or 0)
        completion_raw = int(upstream_usage.get("completion_tokens") or 0)
        total_raw = int(upstream_usage.get("total_tokens") or 0)
        if prompt_raw > 0 or completion_raw > 0 or total_raw > 0:
            prompt_tokens = max(0, prompt_raw)
            completion_tokens = max(0, completion_raw)
            total_tokens = max(total_raw, prompt_tokens + completion_tokens)
            return {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            }

    prompt_tokens = _estimate_messages_tokens(token_counter, messages)
    completion_tokens = token_counter.count_tokens(completion_text) if completion_text else 0
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


def _build_answer_messages(
    *,
    raw_query: str,
    evidence_block: str,
    history: Sequence[Mapping[str, Any]],
    v2_enabled: bool,
) -> list[dict[str, Any]]:
    """Assemble grounded answer messages while keeping history strictly non-factual."""
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": GROUNDED_ANSWER_SYSTEM_PROMPT},
    ]
    prior_clarification = (
        extract_prior_clarification_context(history) if v2_enabled else None
    )
    saw_clarification_turn = False
    for turn in history[-4:]:
        if not isinstance(turn, Mapping):
            continue
        role = str(turn.get("role", "")).strip().lower()
        if v2_enabled:
            clarification_label = extract_prior_clarification_context([turn])
            if clarification_label is not None:
                saw_clarification_turn = True
                messages.append(
                    {
                        "role": "assistant",
                        "content": escape_evidence_tags(clarification_label[:1000]),
                    }
                )
                continue
        content = str(turn.get("content", "")).strip()
        if role in {"user", "assistant"} and content:
            messages.append(
                {"role": role, "content": escape_evidence_tags(content[:1000])}
            )
    if prior_clarification is not None and not saw_clarification_turn:
        messages.append(
            {
                "role": "assistant",
                "content": escape_evidence_tags(prior_clarification[:1000]),
            }
        )
    messages.append(
        {
            "role": "user",
            "content": (
                f"Question: {escape_evidence_tags(raw_query)}\n\n"
                f"Verified Knowledge Passages:\n{evidence_block}"
            ),
        }
    )
    return messages


class RagPipeline:
    """Orchestrates query condensation, hybrid retrieval, negative grounding, and streaming."""

    def __init__(
        self,
        *,
        condenser: QueryCondenser,
        retriever: HybridRetriever,
        chat_model: ChatModel,
        answer_model: str | None = None,
        token_counter: TokenCounter | None = None,
        query_planner: QueryPlanner | None = None,
        v2_enabled: bool = False,
        v2_pipeline: V2RagPipeline | None = None,
    ) -> None:
        self._condenser = condenser
        self._retriever = retriever
        self._chat_model = chat_model
        self._answer_model = answer_model
        self._token_counter: TokenCounter = token_counter or OfflineTiktokenOrFallback()
        self._query_planner = query_planner
        self._v2_enabled = bool(v2_enabled)
        self._v2_pipeline = v2_pipeline

    async def stream(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query: str,
        history: Sequence[Mapping[str, Any]] = (),
        think_mode: bool = False,
        model_profile: str = "everyday",
        effort: str | None = None,
        request_id: str | None = None,
        v2_enabled: bool | None = None,
        emit_understanding_status: bool = True,
    ) -> AsyncIterator[RagEvent]:
        """Yield status, clarification, token, citation, no_answer, error, and done events."""
        effective_v2 = self._v2_enabled if v2_enabled is None else bool(v2_enabled)
        if effective_v2 and self._v2_pipeline is not None:
            async for event in self._v2_pipeline.stream(
                workspace_id=workspace_id,
                user_id=user_id,
                query=query,
                history=history,
                think_mode=think_mode,
                model_profile=model_profile,
                effort=effort,
                request_id=request_id,
                emit_understanding_status=emit_understanding_status,
            ):
                yield event
            return

        resolved_profile = normalize_model_profile(model_profile)
        resolved_effort = normalize_effort(effort, think_mode)
        effective_model, chat_kwargs = resolve_answer_model_params(
            resolved_profile,
            resolved_effort,
            think_mode,
        )

        raw_query = (query or "").strip()
        if not raw_query:
            yield RagEvent(
                "error",
                {
                    "code": "EMPTY_QUERY",
                    "message": "Query must not be empty.",
                    "retryable": False,
                },
            )
            return

        yield RagEvent(
            "status",
            {"stage": "retrieving", "message": "Checking your saved knowledge"},
        )

        use_v2 = effective_v2 and self._query_planner is not None
        if use_v2:
            assert self._query_planner is not None
            try:
                plan_result: QueryPlanResult = await self._query_planner.plan(raw_query, history)
            except asyncio.CancelledError:
                raise
            except QueryPlannerProviderError as exc:
                logger.warning(
                    "Query planner failed (%s)",
                    exc.cause.__class__.__name__
                    if isinstance(exc.cause, Exception)
                    else exc.__class__.__name__,
                )
                error_payload = (
                    _error_payload_from_exception(exc.cause or exc)
                    if isinstance(exc.cause, Exception)
                    else {
                        "code": "PROVIDER_UNAVAILABLE",
                        "message": str(exc),
                        "retryable": True,
                    }
                )
                yield RagEvent("error", error_payload)
                return

            repeat_suppressed = should_suppress_repeat_clarification(history)
            if plan_result.plan.clarification and not repeat_suppressed:
                clarification_data = build_clarification_event_data(
                    question=plan_result.plan.clarification,
                    options=plan_result.clarification_options or None,
                    request_id=request_id,
                )
                yield RagEvent("clarification", clarification_data)

                done_data = build_clarification_done_data(
                    condensed_query=plan_result.plan.standalone_query,
                    prompt_version=plan_result.prompt_version,
                    request_id=clarification_data["request_id"],
                )
                done_data.setdefault(
                    "usage",
                    {
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                    },
                )
                yield RagEvent("done", done_data)
                return

            condensed_query = plan_result.plan.standalone_query
        else:
            condensed_query = await self._condenser.condense(raw_query, history)

        try:
            retrieval = await self._retriever.retrieve(
                workspace_id=workspace_id,
                user_id=user_id,
                query=condensed_query,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Hybrid retrieval failed (%s)",
                exc.__class__.__name__,
            )
            yield RagEvent("error", _error_payload_from_exception(exc))
            return

        logger.info(
            "retrieval_stage_trace %s",
            json.dumps(
                {
                    "request_ref": (
                        hashlib.sha256(str(request_id).encode()).hexdigest()[:16]
                        if request_id is not None
                        else None
                    ),
                    "dense_hits": retrieval.dense_hits,
                    "fts_hits": retrieval.fts_hits,
                    "fused_candidates": retrieval.fused_candidates,
                    "verified_candidates": retrieval.verified_candidates,
                    "reranked_survivors": retrieval.reranked_survivors,
                    "selected_passages": len(retrieval.passages),
                    "degraded_reason": retrieval.degraded_reason,
                    **retrieval.stage_diagnostics,
                },
                separators=(",", ":"),
            ),
        )

        if retrieval.fts_fallback_used:
            zero_usage = {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
            if not retrieval.passages:
                yield RagEvent("token", {"token": SEARCH_LIMITED_MISS_MESSAGE})
                yield RagEvent(
                    "done",
                    {
                        "finish_reason": "degraded_no_match",
                        "degraded": True,
                        "degraded_reason": retrieval.degraded_reason,
                        "condensed_query": condensed_query,
                        "retrieved_count": 0,
                        "citation_count": 0,
                        "model_profile": resolved_profile,
                        "effort": resolved_effort,
                        "effective_model": None,
                        "usage": zero_usage,
                    },
                )
                return

            shown = retrieval.passages[:3]
            lines = [SEARCH_LIMITED_NOTICE, ""]
            citations: list[dict[str, Any]] = []
            for idx, passage in enumerate(shown, start=1):
                label = f"E{idx}"
                loc_parts: list[str] = []
                if passage.page_number is not None:
                    loc_parts.append(f"p. {passage.page_number}")
                if passage.line_start is not None:
                    loc_line = (
                        f"L{passage.line_start}-{passage.line_end}"
                        if passage.line_end is not None and passage.line_end != passage.line_start
                        else f"L{passage.line_start}"
                    )
                    loc_parts.append(loc_line)
                loc_suffix = f" ({', '.join(loc_parts)})" if loc_parts else ""
                lines.append(f"- **[{label}] {passage.title}**{loc_suffix}: {passage.snippet}")
                citations.append(passage.to_citation_dict(label))

            yield RagEvent("token", {"token": "\n".join(lines)})
            for citation in citations:
                yield RagEvent("citation", citation)
            yield RagEvent(
                "done",
                {
                    "finish_reason": "degraded_fts_only",
                    "degraded": True,
                    "degraded_reason": retrieval.degraded_reason,
                    "condensed_query": condensed_query,
                    "retrieved_count": len(shown),
                    "citation_count": len(citations),
                    "model_profile": resolved_profile,
                    "effort": resolved_effort,
                    "effective_model": None,
                    "usage": zero_usage,
                },
            )
            return

        if not retrieval.passages:
            yield RagEvent("no_answer", {"message": NO_ANSWER_MESSAGE})
            yield RagEvent(
                "done",
                {
                    "finish_reason": "no_answer",
                    "condensed_query": condensed_query,
                    "retrieved_count": 0,
                    "citation_count": 0,
                    "usage": {
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                    },
                },
            )
            return

        yield RagEvent(
            "status",
            {"stage": "generating", "message": "Preparing your answer"},
        )

        evidence_block = format_evidence_passages(retrieval.passages)
        messages = _build_answer_messages(
            raw_query=raw_query,
            evidence_block=evidence_block,
            history=history,
            v2_enabled=use_v2,
        )

        token_parts: list[str] = []
        stream_iter = invoke_stream_chat_with_routing(
            self._chat_model,
            messages=messages,
            model=effective_model,
            temperature=0.2,
            chat_kwargs=chat_kwargs,
        )
        try:
            async for delta in stream_iter:
                if not delta:
                    continue
                token_parts.append(delta)
                yield RagEvent("token", {"token": delta})
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "RAG answer streaming failed (%s)",
                exc.__class__.__name__,
            )
            yield RagEvent("error", _error_payload_from_exception(exc))
            return
        finally:
            aclose = getattr(stream_iter, "aclose", None)
            if callable(aclose):
                with contextlib.suppress(Exception):
                    await aclose()

        raw_answer = "".join(token_parts)
        stream_finish_reason = getattr(stream_iter, "finish_reason", None)
        terminal_finish_reason = (
            "length" if stream_finish_reason == "length" else "stop"
        )
        usage_payload = _resolve_stream_usage(
            upstream_usage=getattr(stream_iter, "usage", None),
            token_counter=self._token_counter,
            messages=messages,
            completion_text=raw_answer,
        )

        full_answer = raw_answer.strip()
        if not full_answer or full_answer == NO_ANSWER_MESSAGE:
            yield RagEvent("no_answer", {"message": NO_ANSWER_MESSAGE})
            yield RagEvent(
                "done",
                {
                    "finish_reason": "no_answer",
                    "condensed_query": condensed_query,
                    "retrieved_count": len(retrieval.passages),
                    "citation_count": 0,
                    "model_profile": resolved_profile,
                    "effort": resolved_effort,
                    "effective_model": effective_model,
                    "usage": usage_payload,
                },
            )
            return

        citations = _resolve_citations(full_answer, retrieval.passages)
        for citation in citations:
            yield RagEvent("citation", citation)

        yield RagEvent(
            "done",
            {
                "finish_reason": terminal_finish_reason,
                "condensed_query": condensed_query,
                "retrieved_count": len(retrieval.passages),
                "citation_count": len(citations),
                "model_profile": resolved_profile,
                "effort": resolved_effort,
                "effective_model": effective_model,
                "usage": usage_payload,
            },
        )
