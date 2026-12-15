"""NVIDIA NIM ASR (Automatic Speech Recognition) transcription adapter."""

from __future__ import annotations

import base64
import math
from typing import Any

from app.nvidia.chat import strip_thinking_and_fences
from app.nvidia.client import NvidiaHttpClient
from app.nvidia.schemas import AudioTranscriptionResult, NvidiaUpstreamError

_CHAT_AUDIO_FORMAT_BY_MIME: dict[str, str] = {
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/wave": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/ogg": "ogg",
    "audio/opus": "ogg",
    "audio/webm": "webm",
    "audio/mp4": "mp4",
    "audio/x-m4a": "m4a",
    "audio/m4a": "m4a",
    "audio/flac": "flac",
    "audio/x-flac": "flac",
}


def _resolve_chat_audio_format(filename: str, content_type: str) -> str:
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime in _CHAT_AUDIO_FORMAT_BY_MIME:
        return _CHAT_AUDIO_FORMAT_BY_MIME[mime]
    lower_name = filename.strip().lower()
    for ext in ("wav", "mp3", "ogg", "webm", "mp4", "m4a", "flac"):
        if lower_name.endswith(f".{ext}"):
            return ext
    return "wav"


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
    """TranscribeModel adapter for NVIDIA NIM chat/audio or /v1/audio/transcriptions."""

    def __init__(
        self,
        client: NvidiaHttpClient,
        *,
        asr_url: str = "https://integrate.api.nvidia.com/v1/chat/completions",
        default_model: str = "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
        default_language: str = "",
    ) -> None:
        self._client = client
        self._asr_url = asr_url
        self._default_model = default_model
        self._default_language = default_language.strip()

    async def _transcribe_via_chat_completions(
        self,
        audio_bytes: bytes,
        *,
        filename: str,
        content_type: str,
        resolved_model: str,
        resolved_language: str,
        resolved_prompt: str,
    ) -> AudioTranscriptionResult:
        audio_format = _resolve_chat_audio_format(filename, content_type)
        encoded_audio = base64.b64encode(audio_bytes).decode("ascii")
        instruction_parts = [
            "Transcribe the spoken words in this audio verbatim.",
            "Preserve the speaker's exact language and script (English, Hindi, or Hinglish).",
            "Output ONLY the exact transcribed text with punctuation, or NO_SPEECH if there is no speech.",
        ]
        if resolved_language:
            instruction_parts.append(f"Expected language hint: {resolved_language}.")
        if resolved_prompt:
            instruction_parts.append(f"Context hint: {resolved_prompt}")

        payload: dict[str, Any] = {
            "model": resolved_model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": " ".join(instruction_parts)},
                        {
                            "type": "input_audio",
                            "input_audio": {"data": encoded_audio, "format": audio_format},
                        },
                    ],
                }
            ],
            "temperature": 0.0,
            "max_tokens": 1024,
        }
        response_data = await self._client.post_json(self._asr_url, payload)
        choices = response_data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise NvidiaUpstreamError(
                "NVIDIA ASR chat response missing 'choices'.",
                retryable=True,
                code="ASR_INVALID_RESPONSE",
            )
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        raw_content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(raw_content, str):
            raise NvidiaUpstreamError(
                "NVIDIA ASR chat response missing message content.",
                retryable=True,
                code="ASR_INVALID_RESPONSE",
            )
        cleaned = strip_thinking_and_fences(raw_content).strip()
        if cleaned.upper() in {"NO_SPEECH", "[NO_SPEECH]", "NONE"}:
            cleaned = ""
        parsed_model = response_data.get("model")
        return AudioTranscriptionResult(
            text=cleaned,
            language=resolved_language or None,
            model=(
                parsed_model.strip()
                if isinstance(parsed_model, str) and parsed_model.strip()
                else resolved_model
            ),
            duration_seconds=None,
        )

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
        """Transcribe an audio payload via NVIDIA NIM chat completions input_audio or multipart ASR."""
        if not audio_bytes:
            raise ValueError("audio_bytes must not be empty")

        resolved_model = (model or "").strip() or self._default_model
        resolved_language = (language or "").strip() or self._default_language
        resolved_prompt = (prompt or "").strip()
        resolved_filename = (filename or "").strip() or "audio.wav"
        resolved_content_type = (content_type or "").strip() or "application/octet-stream"

        if self._asr_url.rstrip("/").endswith("/chat/completions"):
            return await self._transcribe_via_chat_completions(
                audio_bytes,
                filename=resolved_filename,
                content_type=resolved_content_type,
                resolved_model=resolved_model,
                resolved_language=resolved_language,
                resolved_prompt=resolved_prompt,
            )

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
