"""Tests for V1_048 Phase 2 backend audio transcription gateway."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from app.ai_client import AiClientProtocol, AiServiceError, HttpAiServiceClient, get_ai_client
from app.cache import CacheService, get_cache
from app.config import Settings, get_settings
from app.db import get_conn
from app.main import app
from app.security import create_access_token
from httpx import ASGITransport, AsyncClient

from tests.conftest import FakeAiClient

_WAV_HEADER = b"RIFF\x24\x00\x00\x00WAVEfmt "
_WEBM_HEADER = b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81"
_OGG_HEADER = b"OggS\x00\x02\x00\x00"
_MP3_ID3_HEADER = b"ID3\x04\x00\x00\x00\x00\x00\x00"
_MP3_SYNC_HEADER = b"\xff\xe0\x00\x00\x00\x00"
_MP4_FTYP_HEADER = b"\x00\x00\x00\x18ftypM4A "
_FLAC_HEADER = b"fLaC\x00\x00\x00\x22"


class _FakeAuthConn:
    """Minimal asyncpg-like connection double for get_auth_context."""

    def __init__(self, row: dict[str, Any]) -> None:
        self._row = row

    async def fetchrow(self, _query: str, *_args: Any) -> dict[str, Any]:
        return self._row


class _AudioTestContext:
    def __init__(
        self,
        *,
        client: AsyncClient,
        ai_client: FakeAiClient,
        cfg: Settings,
        token: str,
        user_id: uuid.UUID,
        workspace_id: uuid.UUID,
    ) -> None:
        self.client = client
        self.ai_client = ai_client
        self.cfg = cfg
        self.token = token
        self.user_id = user_id
        self.workspace_id = workspace_id

    def update_settings(self, **overrides: Any) -> Settings:
        self.cfg = self.cfg.model_copy(update=overrides)
        app.dependency_overrides[get_settings] = lambda: self.cfg
        return self.cfg

    @property
    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


@asynccontextmanager
async def _audio_test_app(
    *,
    knowledge_enabled: bool = True,
    allowed_emails: str = "",
    max_audio_upload_bytes: int = 10 * 1024 * 1024,
) -> AsyncIterator[_AudioTestContext]:
    user_id = uuid.uuid4()
    workspace_id = uuid.uuid4()
    org_id = uuid.uuid4()
    email = "alice@wikime.dev"

    cfg = get_settings().model_copy(
        update={
            "KNOWLEDGE_RAG_ENABLED": knowledge_enabled,
            "KNOWLEDGE_RAG_ALLOWED_EMAILS": allowed_emails,
            "MAX_AUDIO_UPLOAD_BYTES": max_audio_upload_bytes,
            "REDIS_ENABLED": False,
        }
    )
    ai_client = FakeAiClient()
    cache = CacheService.from_settings(cfg)
    fake_conn = _FakeAuthConn(
        {
            "user_id": user_id,
            "email": email,
            "display_name": "Alice",
            "is_active": True,
            "workspace_id": workspace_id,
            "org_id": org_id,
            "workspace_name": "Personal",
            "role": "owner",
        }
    )

    async def _fake_get_conn() -> AsyncIterator[_FakeAuthConn]:
        yield fake_conn

    token, _ = create_access_token(
        user_id=user_id,
        email=email,
        org_id=org_id,
        workspace_id=workspace_id,
        role="owner",
        settings=cfg,
    )

    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_conn] = _fake_get_conn
    app.dependency_overrides[get_cache] = lambda: cache
    app.dependency_overrides[get_ai_client] = lambda: ai_client

    try:
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://testserver",
        ) as async_client:
            yield _AudioTestContext(
                client=async_client,
                ai_client=ai_client,
                cfg=cfg,
                token=token,
                user_id=user_id,
                workspace_id=workspace_id,
            )
    finally:
        app.dependency_overrides.clear()
        await cache.close()


def test_fake_and_http_clients_satisfy_ai_client_protocol() -> None:
    assert isinstance(FakeAiClient(), AiClientProtocol)
    http_client = HttpAiServiceClient(base_url="http://wikime-ai:8001")
    assert isinstance(http_client, AiClientProtocol)


@pytest.mark.asyncio
async def test_transcribe_requires_authentication() -> None:
    async with _audio_test_app() as ctx:
        resp = await ctx.client.post(
            "/api/v1/audio/transcribe",
            files={"file": ("clip.wav", _WAV_HEADER, "audio/wav")},
        )
        assert resp.status_code == 401
        assert ctx.ai_client.transcribe_calls == []


@pytest.mark.asyncio
async def test_transcribe_respects_knowledge_rag_flag_and_allowlist() -> None:
    async with _audio_test_app(knowledge_enabled=False) as ctx:
        resp = await ctx.client.post(
            "/api/v1/audio/transcribe",
            headers=ctx.auth_headers,
            files={"file": ("clip.wav", _WAV_HEADER, "audio/wav")},
        )
        assert resp.status_code == 503
        assert resp.json()["code"] == "KNOWLEDGE_FEATURE_DISABLED"
        assert ctx.ai_client.transcribe_calls == []

        ctx.update_settings(
            KNOWLEDGE_RAG_ENABLED=True,
            KNOWLEDGE_RAG_ALLOWED_EMAILS="other@wikime.dev",
        )
        resp_allowlist = await ctx.client.post(
            "/api/v1/audio/transcribe",
            headers=ctx.auth_headers,
            files={"file": ("clip.wav", _WAV_HEADER, "audio/wav")},
        )
        assert resp_allowlist.status_code == 503
        assert resp_allowlist.json()["code"] == "KNOWLEDGE_FEATURE_DISABLED"
        assert ctx.ai_client.transcribe_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("filename", "payload", "expected_mime"),
    [
        ("sample.wav", _WAV_HEADER, "audio/wav"),
        ("sample.webm", _WEBM_HEADER, "audio/webm"),
        ("sample.ogg", _OGG_HEADER, "audio/ogg"),
        ("sample.mp3", _MP3_ID3_HEADER, "audio/mpeg"),
        ("frame.mp3", _MP3_SYNC_HEADER, "audio/mpeg"),
        ("sample.m4a", _MP4_FTYP_HEADER, "audio/mp4"),
        ("sample.flac", _FLAC_HEADER, "audio/flac"),
    ],
)
async def test_transcribe_valid_audio_formats_and_forwards_request_id(
    filename: str,
    payload: bytes,
    expected_mime: str,
) -> None:
    async with _audio_test_app() as ctx:
        ctx.ai_client.transcribe_response = {
            "text": "Meeting notes on advisory locks",
            "language": "en",
            "model": "whisper-large-v3",
            "duration_seconds": 3.5,
        }
        resp = await ctx.client.post(
            "/api/v1/audio/transcribe",
            headers={**ctx.auth_headers, "X-Request-Id": "req-audio-123"},
            files={"file": (filename, payload, "application/octet-stream")},
            data={"language": "en", "prompt": "WikiMe glossary"},
        )
        assert resp.status_code == 200
        assert resp.json() == {
            "text": "Meeting notes on advisory locks",
            "language": "en",
            "model": "whisper-large-v3",
            "duration_seconds": 3.5,
        }
        assert len(ctx.ai_client.transcribe_calls) == 1
        call = ctx.ai_client.transcribe_calls[0]
        assert call["audio_bytes"] == payload
        assert call["filename"] == filename
        assert call["content_type"] == expected_mime
        assert call["language"] == "en"
        assert call["prompt"] == "WikiMe glossary"
        assert call["request_id"] == "req-audio-123"


@pytest.mark.asyncio
async def test_transcribe_rejects_empty_oversized_and_invalid_magic() -> None:
    async with _audio_test_app(max_audio_upload_bytes=1024) as ctx:
        empty_resp = await ctx.client.post(
            "/api/v1/audio/transcribe",
            headers=ctx.auth_headers,
            files={"file": ("empty.wav", b"", "audio/wav")},
        )
        assert empty_resp.status_code == 400
        assert empty_resp.json()["code"] == "EMPTY_AUDIO_FILE"

        oversized_payload = _WAV_HEADER + (b"\x00" * 1025)
        oversized_resp = await ctx.client.post(
            "/api/v1/audio/transcribe",
            headers=ctx.auth_headers,
            files={"file": ("big.wav", oversized_payload, "audio/wav")},
        )
        assert oversized_resp.status_code == 413
        assert oversized_resp.json()["code"] == "AUDIO_FILE_TOO_LARGE"

        invalid_resp = await ctx.client.post(
            "/api/v1/audio/transcribe",
            headers=ctx.auth_headers,
            files={"file": ("fake.wav", b"not-real-audio-data", "audio/wav")},
        )
        assert invalid_resp.status_code == 415
        assert invalid_resp.json()["code"] == "UNSUPPORTED_AUDIO_FORMAT"
        assert ctx.ai_client.transcribe_calls == []


@pytest.mark.asyncio
async def test_transcribe_rejects_overlong_language_or_prompt_metadata() -> None:
    async with _audio_test_app() as ctx:
        resp_lang = await ctx.client.post(
            "/api/v1/audio/transcribe",
            headers=ctx.auth_headers,
            files={"file": ("clip.wav", _WAV_HEADER, "audio/wav")},
            data={"language": "x" * 33},
        )
        assert resp_lang.status_code == 422

        resp_prompt = await ctx.client.post(
            "/api/v1/audio/transcribe",
            headers=ctx.auth_headers,
            files={"file": ("clip.wav", _WAV_HEADER, "audio/wav")},
            data={"prompt": "p" * 257},
        )
        assert resp_prompt.status_code == 422
        assert ctx.ai_client.transcribe_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("err_status", "err_code", "expected_status"),
    [
        (503, "AI_SERVICE_UNAVAILABLE", 503),
        (502, "AI_SERVICE_ERROR", 502),
        (429, "AI_SERVICE_ERROR", 429),
        (504, "AI_SERVICE_TIMEOUT", 504),
        (401, "AI_SERVICE_ERROR", 502),
    ],
)
async def test_transcribe_propagates_ai_service_error_cleanly(
    err_status: int,
    err_code: str,
    expected_status: int,
) -> None:
    async with _audio_test_app() as ctx:
        ctx.ai_client.transcribe_error = AiServiceError(
            "Upstream audio transcription failure.",
            status_code=err_status,
            code=err_code,
            retryable=True,
        )
        resp = await ctx.client.post(
            "/api/v1/audio/transcribe",
            headers=ctx.auth_headers,
            files={"file": ("clip.webm", _WEBM_HEADER, "audio/webm")},
        )
        assert resp.status_code == expected_status
        body = resp.json()
        assert body["code"] == err_code
        assert body["detail"] == "Upstream audio transcription failure."


@pytest.mark.asyncio
async def test_http_ai_client_transcribe_audio_multipart_and_error_mapping() -> None:
    captured: dict[str, Any] = {}

    def _ok_handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["token"] = request.headers.get("x-internal-service-token")
        captured["request_id"] = request.headers.get("x-request-id")
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content
        return httpx.Response(
            200,
            json={
                "text": "Transcribed output",
                "language": "en",
                "model": "whisper-1",
                "duration_seconds": 2.0,
            },
        )

    client = HttpAiServiceClient(
        base_url="http://wikime-ai:8001",
        internal_token="secret-internal-token",
        audio_timeout=15.0,
        transport=httpx.MockTransport(_ok_handler),
    )
    try:
        res = await client.transcribe_audio(
            audio_bytes=_WAV_HEADER,
            filename="voice.wav",
            content_type="audio/wav",
            language="en",
            prompt="WikiMe",
            request_id="req-http-1",
        )
    finally:
        await client.close()

    assert res["text"] == "Transcribed output"
    assert captured["method"] == "POST"
    assert captured["path"] == "/internal/v1/audio/transcribe"
    assert captured["token"] == "secret-internal-token"
    assert captured["request_id"] == "req-http-1"
    assert captured["content_type"].startswith("multipart/form-data; boundary=")
    assert b'name="file"; filename="voice.wav"' in captured["body"]
    assert b"Content-Type: audio/wav" in captured["body"]
    assert b'name="language"' in captured["body"]
    assert b'name="prompt"' in captured["body"]

    def _err_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503,
            content=json.dumps({"detail": "STT provider busy"}).encode("utf-8"),
            headers={"content-type": "application/json"},
        )

    err_client = HttpAiServiceClient(
        base_url="http://wikime-ai:8001",
        internal_token="secret-internal-token",
        transport=httpx.MockTransport(_err_handler),
    )
    try:
        with pytest.raises(AiServiceError) as exc_info:
            await err_client.transcribe_audio(
                audio_bytes=_WEBM_HEADER,
                filename="voice.webm",
                content_type="audio/webm",
            )
        assert exc_info.value.status_code == 502
        assert exc_info.value.code == "AI_SERVICE_ERROR"
        assert exc_info.value.detail == "STT provider busy"
        assert exc_info.value.retryable is True
    finally:
        await err_client.close()

    def _timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    timeout_client = HttpAiServiceClient(
        base_url="http://wikime-ai:8001",
        transport=httpx.MockTransport(_timeout_handler),
    )
    try:
        with pytest.raises(AiServiceError) as timeout_exc:
            await timeout_client.transcribe_audio(
                audio_bytes=_WAV_HEADER,
                filename="voice.wav",
                content_type="audio/wav",
            )
        assert timeout_exc.value.status_code == 504
        assert timeout_exc.value.code == "AI_SERVICE_TIMEOUT"
    finally:
        await timeout_client.close()
