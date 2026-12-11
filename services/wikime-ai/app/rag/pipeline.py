"""Strictly grounded streaming RAG pipeline emitting typed SSE events."""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from app.nvidia.protocols import ChatModel
from app.nvidia.schemas import NvidiaProviderError
from app.rag.condenser import QueryCondenser
from app.rag.prompts import (
    GROUNDED_ANSWER_SYSTEM_PROMPT,
    NO_ANSWER_MESSAGE,
    escape_evidence_tags,
    format_evidence_passages,
)
from app.rag.retriever import HybridRetriever, RetrievedPassage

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


class RagPipeline:
    """Orchestrates query condensation, hybrid retrieval, negative grounding, and streaming."""

    def __init__(
        self,
        *,
        condenser: QueryCondenser,
        retriever: HybridRetriever,
        chat_model: ChatModel,
        answer_model: str | None = None,
    ) -> None:
        self._condenser = condenser
        self._retriever = retriever
        self._chat_model = chat_model
        self._answer_model = answer_model

    async def stream(
        self,
        *,
        workspace_id: uuid.UUID | str,
        user_id: uuid.UUID | str,
        query: str,
        history: Sequence[Mapping[str, Any]] = (),
        think_mode: bool = False,
    ) -> AsyncIterator[RagEvent]:
        """Yield status, token, citation, no_answer, error, and done events."""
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
            {"stage": "retrieving", "message": "Retrieving saved knowledge..."},
        )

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

        if not retrieval.passages:
            yield RagEvent("no_answer", {"message": NO_ANSWER_MESSAGE})
            yield RagEvent(
                "done",
                {
                    "finish_reason": "no_answer",
                    "condensed_query": condensed_query,
                    "retrieved_count": 0,
                    "citation_count": 0,
                },
            )
            return

        yield RagEvent(
            "status",
            {"stage": "generating", "message": "Generating grounded answer..."},
        )

        evidence_block = format_evidence_passages(retrieval.passages)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": GROUNDED_ANSWER_SYSTEM_PROMPT},
        ]
        for turn in history[-4:]:
            role = str(turn.get("role", "")).strip().lower()
            content = str(turn.get("content", "")).strip()
            if role in {"user", "assistant"} and content:
                messages.append(
                    {"role": role, "content": escape_evidence_tags(content[:1000])}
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

        token_parts: list[str] = []
        stream_iter = self._chat_model.stream_chat(
            messages=messages,
            model=self._answer_model,
            temperature=0.2,
            enable_thinking=bool(think_mode),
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
                try:
                    await aclose()
                except Exception:  # noqa: BLE001
                    pass

        full_answer = "".join(token_parts).strip()
        if not full_answer or full_answer == NO_ANSWER_MESSAGE:
            yield RagEvent("no_answer", {"message": NO_ANSWER_MESSAGE})
            yield RagEvent(
                "done",
                {
                    "finish_reason": "no_answer",
                    "condensed_query": condensed_query,
                    "retrieved_count": len(retrieval.passages),
                    "citation_count": 0,
                },
            )
            return

        citations = _resolve_citations(full_answer, retrieval.passages)
        for citation in citations:
            yield RagEvent("citation", citation)

        yield RagEvent(
            "done",
            {
                "finish_reason": "stop",
                "condensed_query": condensed_query,
                "retrieved_count": len(retrieval.passages),
                "citation_count": len(citations),
            },
        )
