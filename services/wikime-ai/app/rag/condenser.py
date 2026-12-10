"""Multi-turn query condensation with graceful raw-query fallback."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel, Field

from app.nvidia.protocols import ChatModel
from app.rag.prompts import CONDENSE_QUERY_SYSTEM_PROMPT, escape_evidence_tags

logger = logging.getLogger(__name__)


class CondensedQueryOutput(BaseModel):
    """Structured output returned by ANSWER_MODEL when condensing a follow-up."""

    standalone_query: str = Field(..., min_length=1, max_length=1000)


class QueryCondenser:
    """Rewrites ambiguous follow-up queries using recent conversation turns."""

    def __init__(
        self,
        chat_model: ChatModel,
        *,
        model: str | None = None,
        timeout_seconds: float = 10.0,
        max_history_turns: int = 6,
    ) -> None:
        self._chat_model = chat_model
        self._model = model
        self._timeout_seconds = max(0.5, float(timeout_seconds))
        self._max_history_turns = max(1, int(max_history_turns))

    async def condense(
        self,
        query: str,
        history: Sequence[Mapping[str, Any]] = (),
    ) -> str:
        """Condense query with conversation history, falling back to raw query on error/timeout."""
        raw_query = (query or "").strip()
        if not raw_query:
            return ""

        trimmed_history = [
            {
                "role": str(turn.get("role", "user")).strip().lower(),
                "content": escape_evidence_tags(str(turn.get("content", "")).strip()[:1000]),
            }
            for turn in history[-self._max_history_turns :]
            if str(turn.get("content", "")).strip()
            and str(turn.get("role", "")).strip().lower() in {"user", "assistant"}
        ]
        if not trimmed_history:
            return raw_query

        messages = [
            {"role": "system", "content": CONDENSE_QUERY_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "conversation_history": trimmed_history,
                        "follow_up_question": escape_evidence_tags(raw_query),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
            },
        ]

        try:
            result = await asyncio.wait_for(
                self._chat_model.generate_structured(
                    messages=messages,
                    response_model=CondensedQueryOutput,
                    model=self._model,
                    temperature=0.0,
                    max_tokens=256,
                ),
                timeout=self._timeout_seconds,
            )
            condensed = result.standalone_query.strip()
            return condensed or raw_query
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Query condensation failed (%s); falling back to raw query.",
                exc.__class__.__name__,
            )
            return raw_query
