"""NVIDIA NIM ASR (Automatic Speech Recognition) transcription adapter."""

from __future__ import annotations

import math
from typing import Any

from app.nvidia.client import NvidiaHttpClient
from app.nvidia.schemas import AudioTranscriptionResult, NvidiaUpstreamError


def _parse_optional_duration(raw_value: object) -> float | None:
    if raw_value is None:
        return None
    if isinstance(raw_value, bool):
        raise NvidiaUpstreamError(
            "NVIDIA ASR duration must be numeric, not boolean.",
            retryable=False,
            code="ASR_INVALID_DURATION",
        )
    try:
        value = float(raw_value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise NvidiaUpstreamError(
            "NVIDIA ASR returned non-numeric duration.",
            retryable=False,
            code="ASR_INVALID_DURATION",
        ) from exc
    if not math.isfinite(value) or value < 0.0:
        raise NvidiaUpstreamError(
            "NVIDIA ASR returned invalid duration.",
            retryable=False,
            code="ASR_INVALID_DURATION",
        )
    return value


class NvidiaTranscribeAdapter:
    """TranscribeModel adapter for NVIDIA NIM /v1/audio/transcriptions."""

    def __init__(
        self,
        client: NvidiaHttpClient,
        *,
        asr_url: str = "https://integrate.api.nvidia.com/v1/audio/transcriptions",
        default_model: str = "nvidia/parakeet-ctc-1.1b-asr",
        default_language: str = "",
    ) -> None:
        self._client = client
        self._asr_url = asr_url
        self._default_model = default_model
        self._default_language = default_language.strip()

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
        """Transcribe an audio payload via NVIDIA NIM multipart transcriptions API."""
        if not audio_bytes:
            raise ValueError("audio_bytes must not be empty")

        resolved_model = (model or "").strip() or self._default_model
        resolved_language = (language or "").strip() or self._default_language
        resolved_prompt = (prompt or "").strip()
        resolved_filename = (filename or "").strip() or "audio.webm"
        resolved_content_type = (content_type or "").strip() or "application/octet-stream"

        files = {
            "file": (resolved_filename, audio_bytes, resolved_content_type),
        }
        data: dict[str, Any] = {
            "model": resolved_model,
            "response_format": "json",
        }
        if resolved_language:
            data["language"] = resolved_language
        if resolved_prompt:
            data["prompt"] = resolved_prompt

        response_data = await self._client.post_multipart(
            self._asr_url,
            files=files,
            data=data,
        )

        raw_text = response_data.get("text")
        if not isinstance(raw_text, str):
            raise NvidiaUpstreamError(
                "NVIDIA ASR response missing 'text' string.",
                retryable=True,
                code="ASR_INVALID_RESPONSE",
            )

        raw_language = response_data.get("language")
        parsed_language = (
            raw_language.strip()
            if isinstance(raw_language, str) and raw_language.strip()
            else None
        )
        raw_duration = response_data.get("duration")
        if raw_duration is None:
            raw_duration = response_data.get("duration_seconds")
        parsed_duration = _parse_optional_duration(raw_duration)

        raw_model = response_data.get("model")
        parsed_model = (
            raw_model.strip()
            if isinstance(raw_model, str) and raw_model.strip()
            else resolved_model
        )

        return AudioTranscriptionResult(
            text=raw_text.strip(),
            language=parsed_language,
            model=parsed_model,
            duration_seconds=parsed_duration,
        )
