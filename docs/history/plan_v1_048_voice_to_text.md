# Plan: `V1_048` — Full Cross-Browser Voice-to-Text Pipeline

- **Task ID:** `V1_048`
- **Author/Assignee:** `@siddhantdeshwal1`
- **Problem Statement:** Current voice-to-text in `services/wikime-web` relies exclusively on browser `window.SpeechRecognition` (unsupported on Firefox, many Linux Chromium builds, and privacy browsers) and silently falls back to a fake demo phrase (`startSimulation`) in `liveMode` when `SpeechRecognition` is absent or mic capture fails.
- **Goal:** Build an end-to-end, cross-browser, server-backed Voice-to-Text pipeline (`wikime-web` -> `wikime-backend` -> `wikime-ai` -> NVIDIA NIM `/v1/audio/transcriptions`) with real `MediaRecorder` + 16 kHz mono PCM WAV encoding, optional `SpeechRecognition` live interim preview, honest error reporting, and zero fake transcript fallbacks.

## Phase 1 — AI Service ASR Adapter & Infra Wiring (`wikime-ai` + `infra/`)
- [x] Add `ASR_MODEL` (default `"nvidia/parakeet-ctc-1.1b-asr"`), `NVIDIA_ASR_URL` (default `"https://integrate.api.nvidia.com/v1/audio/transcriptions"`), `ASR_LANGUAGE` (default `""`), and `MAX_AUDIO_UPLOAD_BYTES` (default `10485760`) to `services/wikime-ai/app/config.py`
- [x] Implement `NvidiaTranscribeClient` / `transcribe_audio` in `services/wikime-ai/app/nvidia/transcribe.py` using pooled `NvidiaHttpClient` (`ProviderLane.CHAT`), bounded retries, `Retry-After`, and typed `NvidiaAuthError` / `NvidiaRateLimitError` / `NvidiaUpstreamError` / `NvidiaProviderError`
- [x] Expose `POST /internal/v1/audio/transcribe` in `services/wikime-ai/app/main.py` guarded by `verify_internal_service_token`, validating non-empty bounded audio uploads and returning `{text, language, model, duration_seconds}` without logging raw audio or transcripts
- [x] Add `wikime_asr_model` / `wikime_nvidia_asr_url` to `infra/ansible/group_vars/all/main.yml` and `infra/ansible/playbooks/templates/prod.env.j2`, allow `microphone=(self)` in `Caddyfile.j2`, and add `ASR_MODEL` / `NVIDIA_ASR_URL` to `worker_excluded` in `infra/scripts/fetch-oci-secrets.py`
- [x] Add `services/wikime-ai/tests/test_audio_transcribe.py` covering valid transcription, retries, auth failure, and size/empty-audio validation

## Phase 2 — Backend Audio Transcription Gateway (`wikime-backend`)
- [x] Add `MAX_AUDIO_UPLOAD_BYTES` (`10485760`) and `AI_AUDIO_TIMEOUT_SECONDS` (`60.0`) to `services/wikime-backend/app/config.py`
- [x] Add `transcribe_audio(...)` to `AiClientProtocol` / `AiServiceClient` in `services/wikime-backend/app/ai_client.py` forwarding multipart audio to `/internal/v1/audio/transcribe` with `X-Internal-Service-Token` and `X-Request-Id`
- [x] Add `AudioTranscriptionResponse` schema and `POST /api/v1/audio/transcribe` endpoint in `services/wikime-backend/app/chat/{schemas,router}.py` protected by `KnowledgeAuthDep`, validating magic bytes / format (`.wav`, `.webm`, `.ogg`, `.mp3`, `.mp4`, `.m4a`) and size limits
- [x] Add `services/wikime-backend/tests/test_audio_transcribe_api.py` covering auth (`401`), feature-flag gating, valid WAV/WebM upload (`200`), bad magic bytes (`400`/`415`), oversized payload (`413`), and AI upstream error propagation

## Phase 3 — Frontend Cross-Browser Audio Capture & Honest Voice UX (`wikime-web`)
- [x] Add `transcribeAudio(audioBlob, options)` API helper in `services/wikime-web/lib/apiClient.ts` & `dtos.ts` calling `POST /api/v1/audio/transcribe` with Bearer auth & refresh retry
- [x] Implement pure TypeScript 16 kHz mono 16-bit PCM WAV encoder & AudioBuffer resampler (`services/wikime-web/lib/audio/wavEncoder.ts`) with bounded duration (`120s`)
- [x] Upgrade `GlyphMoundVoiceInput` (`services/wikime-web/components/ui/glyph-mound-voice-input.tsx`) to record real audio via `MediaRecorder` + `AnalyserNode`, use `SpeechRecognition` strictly for optional live interim preview, remove fake `startSimulation` fallback in `liveMode`, invoke server transcription on stop, and surface clear error feedback on mic/ASR failures
- [x] Wire `ChatComposer.tsx` & `ai-chat-input.tsx` to `transcribeAudio` and `AlertStack` (`sonner`) error notifications, removing dead `SpeechRecognition`-only fallback
- [x] Add Vitest suites (`__tests__/wav-encoder.test.ts` and `__tests__/voice-input.test.tsx`) verifying WAV headers/PCM encoding, `MediaRecorder` -> `/api/v1/audio/transcribe` flow, no fake transcript fallback in `liveMode`, and error handling

## Phase 4 — Verification, Commits, CI & Production Rollout
- [x] Run full `infra`, `wikime-ai`, `wikime-backend`, and `wikime-web` checks (`format:check`, `lint`, `typecheck`, `test`, `build`, `pytest`)
- [x] Commit in feature-grouped commits (`GENAI=YES`), push to `origin/main`, watch `.github/workflows/ci-deploy.yml` until passing, and verify live deployment + `POST /api/v1/audio/transcribe` + `Permissions-Policy: microphone=(self)` on `alpha-home-01`
