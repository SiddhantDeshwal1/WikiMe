"""NVIDIA NIM Chat adapter with structured JSON (+1 repair) and SSE token streaming."""

from __future__ import annotations

import copy
import json
import re
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping, Sequence
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.nvidia.client import NvidiaHttpClient
from app.nvidia.schemas import (
    ChatUsage,
    NvidiaProviderError,
    NvidiaUpstreamError,
    StructuredOutputError,
    StructuredTruncationError,
)

TModel = TypeVar("TModel", bound=BaseModel)

DEFAULT_MAX_STRUCTURED_RESPONSE_CHARS = 256_000

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.IGNORECASE | re.DOTALL)
_CODE_FENCE_RE = re.compile(
    r"^\s*```(?:json)?\s*\n?(.*?)\n?\s*```\s*$",
    flags=re.IGNORECASE | re.DOTALL,
)


def strip_thinking_and_fences(raw_text: str) -> str:
    """Remove accidental <think>...</think> reasoning blocks and markdown code fences."""
    cleaned = _THINK_BLOCK_RE.sub("", raw_text).strip()
    # Handle truncated unclosed <think> if JSON follows or if wrapping entire output
    if cleaned.lower().startswith("<think>"):
        end_idx = cleaned.lower().find("</think>")
        if end_idx != -1:
            cleaned = cleaned[end_idx + len("</think>") :].strip()
        else:
            cleaned = cleaned[len("<think>") :].strip()
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    return cleaned


def parse_bounded_json_response(
    raw_content: str,
    response_model: type[TModel],
    *,
    finish_reason: str | None = None,
    max_chars: int = DEFAULT_MAX_STRUCTURED_RESPONSE_CHARS,
) -> TModel:
    """Parse and validate structured JSON with explicit size bounds and truncation detection."""
    if finish_reason == "length":
        raise StructuredTruncationError(
            f"Structured output truncated at max_tokens (finish_reason='length') for {response_model.__name__}.",
            retryable=False,
            validation_detail="finish_reason=length",
        )
    if max_chars < 1:
        raise ValueError("max_chars must be >= 1")
    if len(raw_content) > max_chars:
        raise StructuredOutputError(
            f"Structured output exceeded maximum allowed length of {max_chars} chars ({len(raw_content)}).",
            retryable=False,
            code="STRUCTURED_OUTPUT_TOO_LARGE",
            validation_detail=f"len={len(raw_content)} > max_chars={max_chars}",
        )

    cleaned = strip_thinking_and_fences(raw_content)
    if not cleaned:
        raise ValueError("Empty JSON response after stripping thinking/fences.")
    parsed = json.loads(cleaned)
    return response_model.model_validate(parsed)


def _ensure_strict_json_schema(node: Any) -> Any:
    """Return a copy of a JSON schema with additionalProperties=False on object nodes."""
    if isinstance(node, dict):
        result = {k: _ensure_strict_json_schema(v) for k, v in node.items()}
        if result.get("type") == "object" and "additionalProperties" not in result:
            result["additionalProperties"] = False
        return result
    if isinstance(node, list):
        return [_ensure_strict_json_schema(item) for item in node]
    return node


class _StreamingThinkFilter:
    """Stateful filter stripping <think>...</think> blocks across streamed token deltas."""

    _OPEN_TAG = "<think>"
    _CLOSE_TAG = "</think>"

    def __init__(self) -> None:
        self._in_think = False
        self._buffer = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buffer += chunk
        out_parts: list[str] = []

        while self._buffer:
            lower = self._buffer.lower()
            if self._in_think:
                close_idx = lower.find(self._CLOSE_TAG)
                if close_idx != -1:
                    self._buffer = self._buffer[close_idx + len(self._CLOSE_TAG) :]
                    self._in_think = False
                    continue
                keep = self._trailing_tag_prefix_len(lower, self._CLOSE_TAG)
                self._buffer = self._buffer[-keep:] if keep > 0 else ""
                break

            open_idx = lower.find(self._OPEN_TAG)
            if open_idx != -1:
                if open_idx > 0:
                    out_parts.append(self._buffer[:open_idx])
                self._buffer = self._buffer[open_idx + len(self._OPEN_TAG) :]
                self._in_think = True
                continue

            keep = self._trailing_tag_prefix_len(lower, self._OPEN_TAG)
            if keep > 0:
                emit_end = len(self._buffer) - keep
                if emit_end > 0:
                    out_parts.append(self._buffer[:emit_end])
                self._buffer = self._buffer[emit_end:]
                break

            out_parts.append(self._buffer)
            self._buffer = ""

        return "".join(out_parts)

    def flush(self) -> str:
        if self._in_think:
            self._buffer = ""
            return ""
        remaining = self._buffer
        self._buffer = ""
        return remaining

    @staticmethod
    def _trailing_tag_prefix_len(text: str, tag: str) -> int:
        max_len = min(len(text), len(tag) - 1)
        for length in range(max_len, 0, -1):
            if text.endswith(tag[:length]):
                return length
        return 0


def _normalize_usage(raw_usage: Any) -> dict[str, int] | None:
    """Normalize an OpenAI/NIM usage dict into non-negative integer token counts."""
    if not isinstance(raw_usage, Mapping):
        return None
    prompt = raw_usage.get("prompt_tokens")
    completion = raw_usage.get("completion_tokens")
    total = raw_usage.get("total_tokens")
    if prompt is None and completion is None and total is None:
        return None
    prompt_tokens = max(0, int(prompt or 0))
    completion_tokens = max(0, int(completion or 0))
    total_tokens = (
        max(0, int(total)) if total is not None else prompt_tokens + completion_tokens
    )
    if total_tokens == 0 and (prompt_tokens + completion_tokens) > 0:
        total_tokens = prompt_tokens + completion_tokens
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
    }


class _UsageTrackingChatStream:
    """AsyncIterator[str] streaming answer tokens while capturing upstream usage metadata."""

    def __init__(
        self,
        *,
        client: NvidiaHttpClient,
        payload: dict[str, Any],
        include_usage: bool,
        allow_stream_usage_fallback: bool,
        usage_callback: Callable[[dict[str, int]], None] | None = None,
    ) -> None:
        self._client = client
        self._payload = payload
        self._include_usage = include_usage
        self._allow_stream_usage_fallback = allow_stream_usage_fallback
        self._usage_callback = usage_callback
        self._think_filter = _StreamingThinkFilter()
        self._gen: AsyncGenerator[str, None] | None = None
        self.usage: dict[str, int] | None = None
        self.finish_reason: str | None = None

    def __aiter__(self) -> AsyncIterator[str]:
        if self._gen is None:
            self._gen = self._stream_tokens()
        return self

    async def __anext__(self) -> str:
        if self._gen is None:
            self._gen = self._stream_tokens()
        return await self._gen.__anext__()

    async def aclose(self) -> None:
        if self._gen is not None:
            await self._gen.aclose()

    def _record_usage(self, raw_usage: Any) -> None:
        normalized = _normalize_usage(raw_usage)
        if normalized is None:
            return
        self.usage = normalized
        if self._usage_callback is not None:
            self._usage_callback(dict(normalized))

    async def _consume_sse(
        self,
        request_payload: dict[str, Any],
        *,
        on_chunk_received: Callable[[], None] | None = None,
    ) -> AsyncIterator[str]:
        sse_iter = self._client.stream_sse_events("chat/completions", request_payload)
        try:
            async for event in sse_iter:
                if on_chunk_received is not None:
                    on_chunk_received()
                self._record_usage(event.get("usage"))
                choices = event.get("choices")
                if not isinstance(choices, list) or not choices:
                    continue
                first = choices[0]
                if not isinstance(first, dict):
                    continue
                raw_finish_reason = first.get("finish_reason")
                if isinstance(raw_finish_reason, str) and raw_finish_reason.strip():
                    self.finish_reason = raw_finish_reason.strip().lower()
                delta = first.get("delta")
                if not isinstance(delta, dict):
                    continue
                # Explicitly ignore delta["reasoning_content"]; only forward delta["content"].
                content_piece = delta.get("content")
                if not isinstance(content_piece, str) or not content_piece:
                    continue
                filtered = self._think_filter.feed(content_piece)
                if filtered:
                    yield filtered
        finally:
            aclose = getattr(sse_iter, "aclose", None)
            if callable(aclose):
                await aclose()

    async def _stream_tokens(self) -> AsyncGenerator[str, None]:
        initial_payload = copy.deepcopy(self._payload)
        if self._include_usage:
            initial_payload["stream_options"] = {"include_usage": True}

        received_any_event = False

        def _mark_received() -> None:
            nonlocal received_any_event
            received_any_event = True

        try:
            async for piece in self._consume_sse(
                initial_payload, on_chunk_received=_mark_received
            ):
                yield piece
        except NvidiaProviderError as exc:
            if (
                self._include_usage
                and self._allow_stream_usage_fallback
                and not received_any_event
                and exc.status_code in (400, 422)
            ):
                fallback_payload = copy.deepcopy(self._payload)
                fallback_payload.pop("stream_options", None)
                async for piece in self._consume_sse(fallback_payload):
                    yield piece
            else:
                raise

        tail = self._think_filter.flush()
        if tail:
            yield tail


class NvidiaChatAdapter:
    """ChatModel adapter for NVIDIA NIM /v1/chat/completions."""

    def __init__(
        self,
        client: NvidiaHttpClient,
        *,
        default_model: str = "nvidia/nemotron-3.5-super-vl-120b-a12b",
        allow_json_object_fallback: bool = True,
        allow_stream_usage_fallback: bool = True,
        max_structured_chars: int = DEFAULT_MAX_STRUCTURED_RESPONSE_CHARS,
        usage_callback: Callable[[dict[str, int]], None] | None = None,
    ) -> None:
        if max_structured_chars < 1:
            raise ValueError("max_structured_chars must be >= 1")
        self._client = client
        self._default_model = default_model
        self._allow_json_object_fallback = allow_json_object_fallback
        self._allow_stream_usage_fallback = allow_stream_usage_fallback
        self._max_structured_chars = max_structured_chars
        self._usage_callback = usage_callback
        self.last_structured_usage: dict[str, int] | None = None
        self.last_usage: dict[str, int] | None = None
        self._usage_by_model: dict[str, dict[str, int]] = {}

    @property
    def usage_by_model(self) -> dict[str, ChatUsage]:
        """Return cumulative token usage per model across structured and streamed calls."""
        return {
            model: ChatUsage(**counts)
            for model, counts in self._usage_by_model.items()
        }

    def _record_model_usage(self, model: str, delta: dict[str, int]) -> None:
        bucket = self._usage_by_model.setdefault(
            model,
            {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        )
        bucket["prompt_tokens"] += max(0, delta.get("prompt_tokens", 0))
        bucket["completion_tokens"] += max(0, delta.get("completion_tokens", 0))
        bucket["total_tokens"] += max(0, delta.get("total_tokens", 0))

    def _emit_usage_callbacks(
        self,
        usage: dict[str, int],
        per_call_callback: Callable[[dict[str, int]], None] | None,
    ) -> None:
        if per_call_callback is not None:
            per_call_callback(dict(usage))
        if self._usage_callback is not None and self._usage_callback is not per_call_callback:
            self._usage_callback(dict(usage))

    @staticmethod
    def _accumulate_usage(
        total: dict[str, int] | None,
        addition: dict[str, int] | None,
    ) -> dict[str, int] | None:
        if addition is None:
            return total
        if total is None:
            return dict(addition)
        return {
            "prompt_tokens": total["prompt_tokens"] + addition["prompt_tokens"],
            "completion_tokens": total["completion_tokens"] + addition["completion_tokens"],
            "total_tokens": total["total_tokens"] + addition["total_tokens"],
        }

    def _build_structured_payload(
        self,
        *,
        model: str,
        messages: Sequence[dict[str, Any]],
        temperature: float,
        max_tokens: int | None,
        response_format: dict[str, Any],
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": copy.deepcopy(list(messages)),
            "temperature": temperature,
            "response_format": response_format,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        return payload

    async def _request_structured_response(
        self,
        *,
        model: str,
        messages: Sequence[dict[str, Any]],
        temperature: float,
        max_tokens: int | None,
        schema_name: str,
        strict_schema: dict[str, Any],
    ) -> tuple[str, str | None, dict[str, int] | None]:
        json_schema_format: dict[str, Any] = {
            "type": "json_schema",
            "json_schema": {
                "name": schema_name,
                "strict": True,
                "schema": strict_schema,
            },
        }
        payload = self._build_structured_payload(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            response_format=json_schema_format,
        )
        try:
            response_data = await self._client.post_json("chat/completions", payload)
        except NvidiaProviderError as exc:
            if (
                self._allow_json_object_fallback
                and exc.status_code in (400, 422)
            ):
                fallback_payload = self._build_structured_payload(
                    model=model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format={"type": "json_object"},
                )
                response_data = await self._client.post_json(
                    "chat/completions", fallback_payload
                )
            else:
                raise

        return self._extract_structured_payload(response_data)

    async def _request_structured_content(
        self,
        *,
        model: str,
        messages: Sequence[dict[str, Any]],
        temperature: float,
        max_tokens: int | None,
        schema_name: str,
        strict_schema: dict[str, Any],
    ) -> str:
        content, _, _ = await self._request_structured_response(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            schema_name=schema_name,
            strict_schema=strict_schema,
        )
        return content

    @staticmethod
    def _extract_structured_payload(
        response_data: dict[str, Any],
    ) -> tuple[str, str | None, dict[str, int] | None]:
        usage = _normalize_usage(response_data.get("usage"))
        choices = response_data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise NvidiaUpstreamError(
                "NVIDIA chat completion returned no choices.",
                retryable=True,
            )
        first = choices[0]
        if not isinstance(first, dict):
            raise NvidiaUpstreamError(
                "NVIDIA chat completion returned malformed choice.",
                retryable=True,
            )
        raw_finish_reason = first.get("finish_reason")
        finish_reason = (
            raw_finish_reason.strip().lower()
            if isinstance(raw_finish_reason, str)
            else None
        )
        message = first.get("message")
        if not isinstance(message, dict):
            if finish_reason == "length":
                return "", finish_reason, usage
            raise NvidiaUpstreamError(
                "NVIDIA chat completion missing message object.",
                retryable=True,
            )
        content = message.get("content")
        if not isinstance(content, str):
            if finish_reason == "length":
                return "", finish_reason, usage
            raise NvidiaUpstreamError(
                "NVIDIA chat completion missing string content.",
                retryable=True,
            )
        return content, finish_reason, usage

    @classmethod
    def _extract_message_content(cls, response_data: dict[str, Any]) -> str:
        content, _, _ = cls._extract_structured_payload(response_data)
        return content

    def _parse_and_validate(
        self,
        raw_content: str,
        response_model: type[TModel],
        *,
        finish_reason: str | None = None,
    ) -> TModel:
        return parse_bounded_json_response(
            raw_content,
            response_model,
            finish_reason=finish_reason,
            max_chars=self._max_structured_chars,
        )

    async def generate_structured(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        response_model: type[TModel],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        json_schema_name: str | None = None,
        usage_callback: Callable[[dict[str, int]], None] | None = None,
    ) -> TModel:
        """Generate strict JSON output with at most 1 schema-repair retry."""
        resolved_model = model or self._default_model
        schema_name = json_schema_name or response_model.__name__
        strict_schema = _ensure_strict_json_schema(response_model.model_json_schema())
        accumulated_usage: dict[str, int] | None = None

        try:
            raw_content, finish_reason, first_usage = await self._request_structured_response(
                model=resolved_model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                schema_name=schema_name,
                strict_schema=strict_schema,
            )
            accumulated_usage = self._accumulate_usage(accumulated_usage, first_usage)

            try:
                return self._parse_and_validate(
                    raw_content, response_model, finish_reason=finish_reason
                )
            except (ValidationError, json.JSONDecodeError, ValueError) as first_err:
                error_summary = str(first_err)[:600]
                repair_messages = [
                    *messages,
                    {"role": "assistant", "content": raw_content[:2000]},
                    {
                        "role": "user",
                        "content": (
                            "Your previous response did not match the required JSON schema. "
                            f"Validation error: {error_summary}\n"
                            "Return ONLY strictly valid JSON matching the schema with no markdown fences or commentary."
                        ),
                    },
                ]

                (
                    repaired_content,
                    repaired_finish_reason,
                    repair_usage,
                ) = await self._request_structured_response(
                    model=resolved_model,
                    messages=repair_messages,
                    temperature=0.0,
                    max_tokens=max_tokens,
                    schema_name=schema_name,
                    strict_schema=strict_schema,
                )
                accumulated_usage = self._accumulate_usage(accumulated_usage, repair_usage)

                try:
                    return self._parse_and_validate(
                        repaired_content,
                        response_model,
                        finish_reason=repaired_finish_reason,
                    )
                except (ValidationError, json.JSONDecodeError, ValueError) as second_err:
                    raise StructuredOutputError(
                        f"Structured output failed schema validation after 1 repair attempt for {schema_name}.",
                        retryable=True,
                        validation_detail=str(second_err)[:600],
                    ) from second_err
        finally:
            if accumulated_usage is not None:
                self.last_structured_usage = dict(accumulated_usage)
                self.last_usage = dict(accumulated_usage)
                self._record_model_usage(resolved_model, accumulated_usage)
                self._emit_usage_callbacks(accumulated_usage, usage_callback)

    def stream_chat(
        self,
        *,
        messages: Sequence[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        enable_thinking: bool | None = False,
        reasoning_effort: str | None = None,
        include_usage: bool = True,
        usage_callback: Callable[[dict[str, int]], None] | None = None,
    ) -> AsyncIterator[str]:
        """Stream answer tokens cleanly, filtering reasoning_content and <think> tags."""
        resolved_model = model or self._default_model
        payload: dict[str, Any] = {
            "model": resolved_model,
            "messages": copy.deepcopy(list(messages)),
            "temperature": temperature,
            "stream": True,
        }
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort
        elif enable_thinking is not None:
            payload["chat_template_kwargs"] = {"enable_thinking": enable_thinking}
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        previous_stream_usage: dict[str, int] | None = None

        def _on_stream_usage(usage: dict[str, int]) -> None:
            nonlocal previous_stream_usage
            prev = previous_stream_usage or {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            }
            delta = {
                "prompt_tokens": max(0, usage["prompt_tokens"] - prev["prompt_tokens"]),
                "completion_tokens": max(0, usage["completion_tokens"] - prev["completion_tokens"]),
                "total_tokens": max(0, usage["total_tokens"] - prev["total_tokens"]),
            }
            previous_stream_usage = dict(usage)
            self.last_usage = dict(usage)
            self._record_model_usage(resolved_model, delta)
            self._emit_usage_callbacks(usage, usage_callback)

        return _UsageTrackingChatStream(
            client=self._client,
            payload=payload,
            include_usage=include_usage,
            allow_stream_usage_fallback=self._allow_stream_usage_fallback,
            usage_callback=_on_stream_usage,
        )
