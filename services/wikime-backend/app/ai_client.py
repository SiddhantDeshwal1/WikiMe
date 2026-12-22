"""Pooled HTTP and SSE client for internal communication with wikime-ai."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol, TypeAlias, runtime_checkable

import httpx

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

AudioTranscriptionPayload: TypeAlias = dict[str, Any]


class AiServiceError(RuntimeError):
    """Raised when wikime-ai returns an error or cannot be reached."""

    def __init__(
        self,
        detail: str,
        *,
        status_code: int = 502,
        code: str = "AI_SERVICE_ERROR",
        retryable: bool = True,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.code = code
        self.detail = detail
        self.retryable = retryable


@runtime_checkable
class AiClientProtocol(Protocol):
    """Dependency Inversion Protocol for wikime-ai internal HTTP & SSE operations."""

    async def recheck_ingest(
        self,
        *,
        workspace_id: str,
        user_id: str,
        ingest_id: str,
        title: str,
        summary: str,
        claims: Sequence[Any],
        normalized_content_hash: str | None = None,
        analyzed_at: datetime | None = None,
        exclude_item_ids: Sequence[str] = (),
        recent_items: Sequence[dict[str, Any]] = (),
        request_id: str | None = None,
    ) -> dict[str, Any]: ...

    async def generate_merge_draft(
        self,
        *,
        workspace_id: str,
        user_id: str,
        ingest_id: str,
        existing_item_id: str,
        existing_version_id: str | None,
        existing_title: str,
        existing_summary: str,
        existing_text: str,
        existing_claims: Sequence[Any],
        new_title: str,
        new_summary: str,
        new_text: str,
        new_claims: Sequence[Any],
        request_id: str | None = None,
    ) -> dict[str, Any]: ...

    async def semantic_search(
        self,
        *,
        workspace_id: str,
        user_id: str,
        query: str,
        limit: int = 20,
        request_id: str | None = None,
    ) -> list[dict[str, Any]]: ...

    def stream_rag_chat(
        self,
        *,
        workspace_id: str,
        user_id: str,
        conversation_id: str | None,
        query: str,
        history: Sequence[Mapping[str, Any]] = (),
        think_mode: bool = False,
        model_profile: str = "everyday",
        effort: str | None = None,
        allow_general_knowledge: bool = False,
        request_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]: ...

    async def transcribe_audio(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language: str | None = None,
        prompt: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]: ...


class HttpAiServiceClient:
    """Pooled httpx.AsyncClient implementation targeting wikime-ai /internal/v1/*."""

    def __init__(
        self,
        *,
        base_url: str,
        internal_token: str = "",
        request_timeout: float = 60.0,
        stream_timeout: float = 180.0,
        audio_timeout: float = 60.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._internal_token = internal_token.strip()
        self._stream_timeout = httpx.Timeout(
            connect=10.0,
            read=stream_timeout,
            write=30.0,
            pool=10.0,
        )
        self._audio_timeout = httpx.Timeout(
            connect=10.0,
            read=audio_timeout,
            write=30.0,
            pool=10.0,
        )
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            timeout=httpx.Timeout(
                connect=10.0,
                read=request_timeout,
                write=30.0,
                pool=10.0,
            ),
            limits=httpx.Limits(
                max_connections=100,
                max_keepalive_connections=20,
            ),
            transport=transport,
        )

    def _build_headers(
        self,
        *,
        request_id: str | None = None,
        accept: str = "application/json",
    ) -> dict[str, str]:
        headers = {"Accept": accept}
        if self._internal_token:
            headers["X-Internal-Service-Token"] = self._internal_token
        if request_id:
            headers["X-Request-Id"] = request_id
        return headers

    async def close(self) -> None:
        await self._client.aclose()

    async def _post_and_parse(
        self,
        path: str,
        *,
        request_id: str | None = None,
        timeout_detail: str = "AI service request timed out.",
        **post_kwargs: Any,
    ) -> dict[str, Any]:
        try:
            response = await self._client.post(
                path,
                headers=self._build_headers(request_id=request_id),
                **post_kwargs,
            )
        except httpx.TimeoutException as exc:
            raise AiServiceError(
                timeout_detail,
                status_code=504,
                code="AI_SERVICE_TIMEOUT",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise AiServiceError(
                f"Failed to communicate with AI service: {exc}",
                status_code=503,
                code="AI_SERVICE_UNAVAILABLE",
                retryable=True,
            ) from exc

        if response.status_code >= 400:
            detail = f"AI service returned HTTP {response.status_code}."
            try:
                err_body = response.json()
                if isinstance(err_body, dict) and err_body.get("detail"):
                    detail = str(err_body["detail"])
            except Exception:
                logger.debug("Failed to parse AI error response JSON", exc_info=True)
            raise AiServiceError(
                detail,
                status_code=502 if response.status_code >= 500 else response.status_code,
                code="AI_SERVICE_ERROR",
                retryable=response.status_code >= 500 or response.status_code == 429,
            )

        data = response.json()
        return data if isinstance(data, dict) else {"data": data}

    async def _post_json(
        self,
        path: str,
        payload: dict[str, Any],
        *,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        return await self._post_and_parse(
            path,
            request_id=request_id,
            json=payload,
        )

    async def transcribe_audio(
        self,
        *,
        audio_bytes: bytes,
        filename: str,
        content_type: str,
        language: str | None = None,
        prompt: str | None = None,
        request_id: str | None = None,
    ) -> AudioTranscriptionPayload:
        form_data: dict[str, str] = {}
        if language is not None and language.strip():
            form_data["language"] = language.strip()
        if prompt is not None and prompt.strip():
            form_data["prompt"] = prompt.strip()

        return await self._post_and_parse(
            "/internal/v1/audio/transcribe",
            request_id=request_id,
            timeout_detail="AI audio transcription request timed out.",
            files={"file": (filename, audio_bytes, content_type)},
            data=form_data or None,
            timeout=self._audio_timeout,
        )

    async def recheck_ingest(
        self,
        *,
        workspace_id: str,
        user_id: str,
        ingest_id: str,
        title: str,
        summary: str,
        claims: Sequence[Any],
        normalized_content_hash: str | None = None,
        analyzed_at: datetime | None = None,
        exclude_item_ids: Sequence[str] = (),
        recent_items: Sequence[dict[str, Any]] = (),
        request_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "workspace_id": workspace_id,
            "user_id": user_id,
            "ingest_id": ingest_id,
            "title": title,
            "summary": summary,
            "claims": list(claims),
            "normalized_content_hash": normalized_content_hash,
            "analyzed_at": analyzed_at.isoformat() if analyzed_at else None,
            "exclude_item_ids": list(exclude_item_ids),
            "recent_items": list(recent_items),
        }
        return await self._post_json(
            "/internal/v1/ingest/recheck",
            payload,
            request_id=request_id,
        )

    async def generate_merge_draft(
        self,
        *,
        workspace_id: str,
        user_id: str,
        ingest_id: str,
        existing_item_id: str,
        existing_version_id: str | None,
        existing_title: str,
        existing_summary: str,
        existing_text: str,
        existing_claims: Sequence[Any],
        new_title: str,
        new_summary: str,
        new_text: str,
        new_claims: Sequence[Any],
        request_id: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "workspace_id": workspace_id,
            "user_id": user_id,
            "ingest_id": ingest_id,
            "existing_item_id": existing_item_id,
            "existing_version_id": existing_version_id,
            "existing_title": existing_title,
            "existing_summary": existing_summary,
            "existing_text": existing_text,
            "existing_claims": list(existing_claims),
            "new_title": new_title,
            "new_summary": new_summary,
            "new_text": new_text,
            "new_claims": list(new_claims),
        }
        return await self._post_json(
            "/internal/v1/conflicts/merge-draft",
            payload,
            request_id=request_id,
        )

    async def semantic_search(
        self,
        *,
        workspace_id: str,
        user_id: str,
        query: str,
        limit: int = 20,
        request_id: str | None = None,
    ) -> list[dict[str, Any]]:
        payload = {
            "workspace_id": workspace_id,
            "user_id": user_id,
            "query": query,
            "limit": limit,
        }
        data = await self._post_json(
            "/internal/v1/search/semantic",
            payload,
            request_id=request_id,
        )
        hits = data.get("hits") or data.get("results") or []
        return [item for item in hits if isinstance(item, dict)]

    async def stream_rag_chat(
        self,
        *,
        workspace_id: str,
        user_id: str,
        conversation_id: str | None,
        query: str,
        history: Sequence[Mapping[str, Any]] = (),
        think_mode: bool = False,
        model_profile: str = "everyday",
        effort: str | None = None,
        allow_general_knowledge: bool = False,
        request_id: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        payload: dict[str, Any] = {
            "workspace_id": workspace_id,
            "user_id": user_id,
            "conversation_id": conversation_id,
            "query": query,
            "history": [dict(turn) for turn in history],
            "think_mode": bool(think_mode),
            "model_profile": model_profile,
            "effort": effort,
            "allow_general_knowledge": bool(allow_general_knowledge),
            "request_id": request_id,
        }
        headers = self._build_headers(
            request_id=request_id,
            accept="text/event-stream",
        )

        event_name = "message"
        data_lines: list[str] = []

        def _flush_event() -> dict[str, Any] | None:
            nonlocal event_name, data_lines
            if not data_lines:
                event_name = "message"
                return None
            raw_data = "\n".join(data_lines)
            current_event = event_name or "message"
            event_name = "message"
            data_lines = []

            if raw_data.strip() == "[DONE]":
                return {"event": "done", "data": {"finish_reason": "stop"}}
            try:
                parsed = json.loads(raw_data)
                if not isinstance(parsed, dict):
                    parsed = {"value": parsed}
            except json.JSONDecodeError:
                parsed = {"message": raw_data}
            return {"event": current_event, "data": parsed}

        try:
            async with self._client.stream(
                "POST",
                "/internal/v1/rag/stream",
                json=payload,
                headers=headers,
                timeout=self._stream_timeout,
            ) as response:
                if response.status_code >= 400:
                    raw_err = await response.aread()
                    detail = f"AI stream failed with HTTP {response.status_code}."
                    try:
                        parsed_err = json.loads(raw_err.decode("utf-8"))
                        if isinstance(parsed_err, dict) and parsed_err.get("detail"):
                            detail = str(parsed_err["detail"])
                    except Exception:
                        logger.debug("Failed to parse AI stream error JSON", exc_info=True)
                    raise AiServiceError(
                        detail,
                        status_code=(
                            502 if response.status_code >= 500 else response.status_code
                        ),
                        code="AI_STREAM_ERROR",
                        retryable=response.status_code >= 500,
                    )

                async for line in response.aiter_lines():
                    if line == "":
                        event_obj = _flush_event()
                        if event_obj is not None:
                            yield event_obj
                        continue
                    if line.startswith(":"):
                        continue
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())

                trailing = _flush_event()
                if trailing is not None:
                    yield trailing
        except httpx.TimeoutException as exc:
            raise AiServiceError(
                "AI stream timed out.",
                status_code=504,
                code="AI_STREAM_TIMEOUT",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise AiServiceError(
                f"AI stream connection error: {exc}",
                status_code=503,
                code="AI_SERVICE_UNAVAILABLE",
                retryable=True,
            ) from exc


_ai_client: HttpAiServiceClient | None = None


def init_ai_client(cfg: Settings) -> HttpAiServiceClient:
    """Initialize the shared pooled HttpAiServiceClient."""
    global _ai_client
    _ai_client = HttpAiServiceClient(
        base_url=cfg.AI_SERVICE_URL,
        internal_token=cfg.AI_INTERNAL_TOKEN,
        request_timeout=cfg.AI_REQUEST_TIMEOUT_SECONDS,
        stream_timeout=cfg.AI_STREAM_TIMEOUT_SECONDS,
        audio_timeout=cfg.AI_AUDIO_TIMEOUT_SECONDS,
    )
    return _ai_client


async def close_ai_client() -> None:
    """Close the shared HttpAiServiceClient on application shutdown."""
    global _ai_client
    if _ai_client is not None:
        await _ai_client.close()
        _ai_client = None


def get_ai_client() -> AiClientProtocol:
    """FastAPI dependency returning the active AiClientProtocol instance."""
    global _ai_client
    if _ai_client is None:
        _ai_client = init_ai_client(get_settings())
    return _ai_client
