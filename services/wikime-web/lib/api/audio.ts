import { API_ENDPOINTS } from '@/lib/constants';
import type { AudioTranscriptionResponseDTO } from '@/lib/dtos';
import { apiFetch, parseApiErrorResponse } from '@/lib/api/http';

function defaultAudioFilename(mimeType: string): string {
  const normalized = mimeType.toLowerCase();
  if (normalized.includes('wav')) return 'recording.wav';
  if (normalized.includes('mp4') || normalized.includes('m4a')) return 'recording.m4a';
  if (normalized.includes('ogg')) return 'recording.ogg';
  if (normalized.includes('mpeg') || normalized.includes('mp3')) return 'recording.mp3';
  return 'recording.webm';
}

export async function transcribeAudio(
  audioBlob: Blob,
  options?: { filename?: string; language?: string; signal?: AbortSignal },
): Promise<AudioTranscriptionResponseDTO> {
  const formData = new FormData();
  const filename = options?.filename ?? defaultAudioFilename(audioBlob.type);
  formData.append('file', audioBlob, filename);
  if (options?.language) {
    formData.append('language', options.language);
  }

  const response = await apiFetch(API_ENDPOINTS.AUDIO_TRANSCRIBE, {
    method: 'POST',
    body: formData,
    signal: options?.signal,
  });

  if (!response.ok) {
    throw await parseApiErrorResponse(response, 'Unable to transcribe audio.');
  }

  return (await response.json()) as AudioTranscriptionResponseDTO;
}
