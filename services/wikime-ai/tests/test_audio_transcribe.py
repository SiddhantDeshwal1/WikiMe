"""Unit and endpoint tests for NVIDIA ASR transcription adapter and /internal/v1/audio/transcribe."""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.config import ModelRoleConfig, Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.nvidia import (  # noqa: E402
    AudioTranscriptionResult,
    NvidiaAuthError,
    NvidiaHttpClient,
    NvidiaModelProvider,
    NvidiaProviderError,
    NvidiaRateLimitError,
    NvidiaTranscribeAdapter,
    NvidiaUpstreamError,
)


def _wav_bytes(payload: bytes = b"\x00\x01\x02\x03") -> bytes:
    return b"RIFF\x24\x00\x00\x00WAVEfmt " + payload


def _webm_bytes() -> bytes:
    return b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01"


def _ogg_bytes() -> bytes:
    return b"OggS\x00\x02\x00\x00\x00\x00\x00\x00\x00\x00"


def _mp3_id3_bytes() -> bytes:
    return b"ID3\x03\x00\x00\x00\x00\x00\x00"


def _mp3_sync_bytes() -> bytes:
    return b"\xff\xfb\x90\x00\x00\x00\x00\x00"


def _mp4_bytes() -> bytes:
    return b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00"


def _flac_bytes() -> bytes:
    return b"fLaC\x00\x00\x00\x22\x10\x00\x10\x00"


def test_asr_settings_defaults_and_model_role_config(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Settings(_env_file=None)
    assert cfg.ASR_MODEL == "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
    assert cfg.NVIDIA_ASR_URL == "https://integrate.api.nvidia.com/v1/chat/completions"
    assert cfg.ASR_LANGUAGE == ""
    assert cfg.MAX_AUDIO_UPLOAD_BYTES == 10 * 1024 * 1024
    assert cfg.model_roles().asr_model == "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"

    legacy_roles = ModelRoleConfig(
        structure_model="s",
        conflict_model="c",
        answer_model="a",
        embedding_model="e",
        rerank_model="r",
        embedding_dimension=2048,
    )
    assert legacy_roles.asr_model == ""

    monkeypatch.setenv("ASR_MODEL", "custom/asr-model")
    monkeypatch.setenv("NVIDIA_ASR_URL", "https://example.invalid/v1/audio/transcriptions")
    monkeypatch.setenv("ASR_LANGUAGE", "en")
    monkeypatch.setenv("MAX_AUDIO_UPLOAD_BYTES", "2048")
    custom_cfg = Settings(_env_file=None)
    assert custom_cfg.ASR_MODEL == "custom/asr-model"
    assert custom_cfg.NVIDIA_ASR_URL == "https://example.invalid/v1/audio/transcriptions"
    assert custom_cfg.ASR_LANGUAGE == "en"
    assert custom_cfg.MAX_AUDIO_UPLOAD_BYTES == 2048
    assert custom_cfg.model_roles().asr_model == "custom/asr-model"


@pytest.mark.asyncio
async def test_post_multipart_sets_boundary_retries_and_maps_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    attempts = 0
    sleep_delays: list[float] = []
    observed_content_types: list[str] = []

    async def fake_sleep(delay: float) -> None:
        sleep_delays.append(delay)

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        assert request.headers["Authorization"] == "Bearer nvapi-multipart-secret"
        ct = request.headers.get("Content-Type", "")
        observed_content_types.append(ct)
        assert ct.startswith("multipart/form-data; boundary=")
        body = request.read()
        assert b'name="model"' in body
        assert b"nvidia/parakeet-ctc-1.1b-asr" in body
        assert b'name="file"; filename="clip.wav"' in body
        if attempts == 1:
            return httpx.Response(429, headers={"Retry-After": "2"}, json={"error": "rate"})
        if attempts == 2:
            return httpx.Response(503, json={"error": "busy"})
        return httpx.Response(200, json={"text": "hello world"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(
            api_key="nvapi-multipart-secret",
            max_retries=2,
            http_client=async_client,
            sleep_fn=fake_sleep,
            jitter_fn=lambda _: 0.1,
        )
        res = await client.post_multipart(
            "https://integrate.api.nvidia.com/v1/audio/transcriptions",
            files={"file": ("clip.wav", _wav_bytes(), "audio/wav")},
            data={"model": "nvidia/parakeet-ctc-1.1b-asr", "response_format": "json"},
        )

    assert res == {"text": "hello world"}
    assert attempts == 3
    assert len(observed_content_types) == 3
    assert sleep_delays[0] == pytest.approx(2.1)
    assert sleep_delays[1] == pytest.approx(1.1)  # 0.5 * 2^1 + 0.1
    combined_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert "nvapi-multipart-secret" not in combined_logs


@pytest.mark.asyncio
async def test_post_multipart_auth_and_rate_limit_and_invalid_json_errors() -> None:
    async def auth_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "bad key"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(auth_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-bad", max_retries=2, http_client=async_client)
        with pytest.raises(NvidiaAuthError):
            await client.post_multipart(
                "audio/transcriptions",
                files={"file": ("a.wav", _wav_bytes(), "audio/wav")},
                data={"model": "m"},
            )

    async def rl_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "3"})

    async def no_sleep(_: float) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(rl_handler)) as async_client:
        client = NvidiaHttpClient(
            api_key="nvapi-key",
            max_retries=1,
            http_client=async_client,
            sleep_fn=no_sleep,
            jitter_fn=lambda _: 0.0,
        )
        with pytest.raises(NvidiaRateLimitError) as rl_exc:
            await client.post_multipart(
                "audio/transcriptions",
                files={"file": ("a.wav", _wav_bytes(), "audio/wav")},
                data={"model": "m"},
            )
    assert rl_exc.value.retry_after_seconds == 3.0

    async def bad_json_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not-json")

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_json_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", max_retries=0, http_client=async_client)
        with pytest.raises(NvidiaUpstreamError):
            await client.post_multipart(
                "audio/transcriptions",
                files={"file": ("a.wav", _wav_bytes(), "audio/wav")},
                data={"model": "m"},
            )


@pytest.mark.asyncio
async def test_post_multipart_concurrency_semaphore_caps_in_flight() -> None:
    in_flight = 0
    max_observed = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal in_flight, max_observed
        in_flight += 1
        max_observed = max(max_observed, in_flight)
        await asyncio.sleep(0.02)
        in_flight -= 1
        return httpx.Response(200, json={"text": "ok"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(
            api_key="nvapi-key",
            max_concurrent_requests=2,
            http_client=async_client,
        )
        results = await asyncio.gather(
            *(
                client.post_multipart(
                    "audio/transcriptions",
                    files={"file": ("a.wav", _wav_bytes(), "audio/wav")},
                    data={"model": "m"},
                )
                for _ in range(5)
            )
        )

    assert len(results) == 5
    assert max_observed <= 2


@pytest.mark.asyncio
async def test_transcribe_adapter_chat_completions_omni_default() -> None:
    seen_payloads: list[dict[str, Any]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://integrate.api.nvidia.com/v1/chat/completions"
        import json as _json

        body = _json.loads(request.read())
        seen_payloads.append(body)
        audio_part = body["messages"][0]["content"][1]["input_audio"]
        if audio_part["data"].startswith("UklGRiQAAABXQVZFfmtg") or len(seen_payloads) == 2:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"role": "assistant", "content": "NO_SPEECH"}}]},
            )
        return httpx.Response(
            200,
            json={
                "model": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "<think>listening</think>\n  What is SkyBridge-2048?  ",
                        }
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        adapter = NvidiaTranscribeAdapter(client, default_language="en")
        res = await adapter.transcribe_audio(
            _wav_bytes(),
            filename="note.wav",
            content_type="audio/wav",
        )
        res_empty = await adapter.transcribe_audio(
            _wav_bytes(),
            filename="silence.wav",
            content_type="audio/wav",
        )

    assert res == AudioTranscriptionResult(
        text="What is SkyBridge-2048?",
        language="en",
        model="nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        duration_seconds=None,
    )
    assert res_empty.text == ""
    assert seen_payloads[0]["messages"][0]["content"][1]["input_audio"]["format"] == "wav"
    assert "chat_template_kwargs" not in seen_payloads[0]


@pytest.mark.asyncio
async def test_transcribe_adapter_and_provider_from_settings() -> None:
    seen_bodies: list[bytes] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://integrate.api.nvidia.com/v1/audio/transcriptions"
        seen_bodies.append(request.read())
        return httpx.Response(
            200,
            json={
                "text": "  Meeting notes about WikiMe architecture.  \n",
                "language": " en ",
                "duration": 4.25,
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        adapter = NvidiaTranscribeAdapter(
            client,
            asr_url="https://integrate.api.nvidia.com/v1/audio/transcriptions",
            default_model="nvidia/parakeet-ctc-1.1b-asr",
            default_language="en",
        )
        res = await adapter.transcribe_audio(
            _webm_bytes(),
            filename="note.webm",
            content_type="audio/webm",
            prompt="WikiMe architecture",
        )

    assert res == AudioTranscriptionResult(
        text="Meeting notes about WikiMe architecture.",
        language="en",
        model="nvidia/parakeet-ctc-1.1b-asr",
        duration_seconds=4.25,
    )
    assert b'name="language"' in seen_bodies[0]
    assert b'name="prompt"' in seen_bodies[0]
    assert b'name="response_format"' in seen_bodies[0]
    assert b"json" in seen_bodies[0]

    cfg = Settings(_env_file=None, NVIDIA_API_KEY="nvapi-key", ASR_MODEL="custom/parakeet")
    provider = NvidiaModelProvider.from_settings(cfg)
    assert provider.transcribe._default_model == "custom/parakeet"
    await provider.aclose()


@pytest.mark.asyncio
async def test_transcribe_adapter_rejects_missing_text_and_bad_duration() -> None:
    async def missing_text_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"language": "en"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(missing_text_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        adapter = NvidiaTranscribeAdapter(
            client,
            asr_url="https://integrate.api.nvidia.com/v1/audio/transcriptions",
        )
        with pytest.raises(NvidiaUpstreamError) as exc_info:
            await adapter.transcribe_audio(
                _wav_bytes(),
                filename="a.wav",
                content_type="audio/wav",
            )
    assert exc_info.value.code == "ASR_INVALID_RESPONSE"

    async def bad_duration_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"text": "ok", "duration": "NaN"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(bad_duration_handler)) as async_client:
        client = NvidiaHttpClient(api_key="nvapi-key", http_client=async_client)
        adapter = NvidiaTranscribeAdapter(
            client,
            asr_url="https://integrate.api.nvidia.com/v1/audio/transcriptions",
        )
        with pytest.raises(NvidiaUpstreamError) as dur_exc:
            await adapter.transcribe_audio(
                _wav_bytes(),
                filename="a.wav",
                content_type="audio/wav",
            )
    assert dur_exc.value.code == "ASR_INVALID_DURATION"


class _FakeTranscribeProvider:
    def __init__(
        self,
        *,
        result: AudioTranscriptionResult | None = None,
        error: Exception | None = None,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self._result = result or AudioTranscriptionResult(
            text="Transcribed memory note.",
            language="en",
            model="nvidia/parakeet-ctc-1.1b-asr",
            duration_seconds=2.5,
        )
        self._error = error

    async def transcribe_audio(
        self,
        audio_bytes: bytes,
        *,
        filename: str,
        content_type: str,
        language: str | None = None,
        prompt: str | None = None,
        model: str | None = None,
    ) -> AudioTranscriptionResult:
        self.calls.append(
            {
                "size": len(audio_bytes),
                "filename": filename,
                "content_type": content_type,
                "language": language,
                "prompt": prompt,
                "model": model,
            }
        )
        if self._error is not None:
            raise self._error
        return self._result

    async def aclose(self) -> None:
        return None


def test_transcribe_endpoint_auth_and_ai_disabled_and_validation() -> None:
    cfg = Settings(
        _env_file=None,
        AI_INTERNAL_TOKEN="secret-internal-token",
        AI_ENABLED=True,
        QDRANT_ENABLED=False,
        MAX_AUDIO_UPLOAD_BYTES=1024,
    )
    fake_provider = _FakeTranscribeProvider()
    app = create_app(cfg=cfg, model_provider=fake_provider)

    with TestClient(app) as client:
        # Missing/wrong token -> 401
        r_unauth = client.post(
            "/internal/v1/audio/transcribe",
            files={"file": ("clip.wav", _wav_bytes(), "audio/wav")},
        )
        assert r_unauth.status_code == 401

        headers = {"X-Internal-Service-Token": "secret-internal-token"}

        # Empty upload -> 400
        r_empty = client.post(
            "/internal/v1/audio/transcribe",
            headers=headers,
            files={"file": ("empty.wav", b"", "audio/wav")},
        )
        assert r_empty.status_code == 400

        # Oversized upload -> 413
        oversized = _wav_bytes(b"\x00" * 1025)
        r_large = client.post(
            "/internal/v1/audio/transcribe",
            headers=headers,
            files={"file": ("big.wav", oversized, "audio/wav")},
        )
        assert r_large.status_code == 413

        # Unsupported magic bytes -> 415
        r_bad_fmt = client.post(
            "/internal/v1/audio/transcribe",
            headers=headers,
            files={"file": ("notes.txt", b"not actually audio bytes", "audio/wav")},
        )
        assert r_bad_fmt.status_code == 415

    # AI_ENABLED=false -> 503
    disabled_cfg = Settings(
        _env_file=None,
        AI_INTERNAL_TOKEN="secret-internal-token",
        AI_ENABLED=False,
        QDRANT_ENABLED=False,
    )
    disabled_app = create_app(cfg=disabled_cfg, model_provider=_FakeTranscribeProvider())
    with TestClient(disabled_app) as client:
        r_disabled = client.post(
            "/internal/v1/audio/transcribe",
            headers={"X-Internal-Service-Token": "secret-internal-token"},
            files={"file": ("clip.wav", _wav_bytes(), "audio/wav")},
        )
        assert r_disabled.status_code == 503


@pytest.mark.parametrize(
    ("filename", "payload", "upload_ct", "expected_ct"),
    [
        ("clip.wav", _wav_bytes(), "audio/wav", "audio/wav"),
        ("clip.webm", _webm_bytes(), "audio/webm;codecs=opus", "audio/webm;codecs=opus"),
        ("clip.ogg", _ogg_bytes(), "application/octet-stream", "audio/ogg"),
        ("clip.mp3", _mp3_id3_bytes(), "audio/mpeg", "audio/mpeg"),
        ("clip_sync.mp3", _mp3_sync_bytes(), "application/octet-stream", "audio/mpeg"),
        ("clip.m4a", _mp4_bytes(), "audio/mp4", "audio/mp4"),
        ("clip.flac", _flac_bytes(), "audio/flac", "audio/flac"),
    ],
)
def test_transcribe_endpoint_accepts_supported_audio_formats(
    filename: str,
    payload: bytes,
    upload_ct: str,
    expected_ct: str,
) -> None:
    cfg = Settings(
        _env_file=None,
        AI_INTERNAL_TOKEN="secret-internal-token",
        AI_ENABLED=True,
        QDRANT_ENABLED=False,
    )
    fake_provider = _FakeTranscribeProvider()
    app = create_app(cfg=cfg, model_provider=fake_provider)

    with TestClient(app) as client:
        resp = client.post(
            "/internal/v1/audio/transcribe",
            headers={"X-Internal-Service-Token": "secret-internal-token"},
            files={"file": (filename, payload, upload_ct)},
            data={"language": "en", "prompt": "WikiMe"},
        )

    assert resp.status_code == 200
    assert resp.json() == {
        "text": "Transcribed memory note.",
        "language": "en",
        "model": "nvidia/parakeet-ctc-1.1b-asr",
        "duration_seconds": 2.5,
    }
    assert len(fake_provider.calls) == 1
    assert fake_provider.calls[0]["filename"] == filename
    assert fake_provider.calls[0]["content_type"] == expected_ct
    assert fake_provider.calls[0]["language"] == "en"
    assert fake_provider.calls[0]["prompt"] == "WikiMe"
    assert fake_provider.calls[0]["model"] == "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"


@pytest.mark.parametrize(
    ("exc", "expected_status"),
    [
        (NvidiaAuthError("NVIDIA_API_KEY nvapi-secret-leak invalid", status_code=401), 503),
        (NvidiaRateLimitError("429 from upstream", retry_after_seconds=5.0), 429),
        (NvidiaUpstreamError("upstream failed with SECRET_AUDIO_TEXT", status_code=502), 502),
        (NvidiaProviderError("bad request SECRET_TRANSCRIPT_TEXT", status_code=400), 502),
    ],
)
def test_transcribe_endpoint_maps_provider_errors_without_leaks(
    exc: Exception,
    expected_status: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING)
    cfg = Settings(
        _env_file=None,
        AI_INTERNAL_TOKEN="secret-internal-token",
        AI_ENABLED=True,
        QDRANT_ENABLED=False,
    )
    fake_provider = _FakeTranscribeProvider(error=exc)
    app = create_app(cfg=cfg, model_provider=fake_provider)

    with TestClient(app) as client:
        resp = client.post(
            "/internal/v1/audio/transcribe",
            headers={"X-Internal-Service-Token": "secret-internal-token"},
            files={"file": ("clip.wav", _wav_bytes(b"RAW_AUDIO_MARKER"), "audio/wav")},
        )

    assert resp.status_code == expected_status
    body_text = resp.text
    combined_logs = "\n".join(r.getMessage() for r in caplog.records)
    for sensitive in (
        "nvapi-secret-leak",
        "SECRET_AUDIO_TEXT",
        "SECRET_TRANSCRIPT_TEXT",
        "RAW_AUDIO_MARKER",
        "secret-internal-token",
    ):
        assert sensitive not in body_text
        assert sensitive not in combined_logs
