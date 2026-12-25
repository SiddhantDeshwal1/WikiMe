import React from 'react';
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { ChatComposer } from '@/components/chat/ChatComposer';
import { PromptInput } from '@/components/ui/ai-chat-input';
import { GlyphMoundVoiceInput } from '@/components/ui/glyph-mound-voice-input';
import { transcribeAudio } from '@/lib/apiClient';
import { useAuthStore } from '@/stores/authStore';

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: vi.fn(),
    push: vi.fn(),
    prefetch: vi.fn(),
  }),
}));

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}));

const DEMO_PHRASE = 'Explain how knowledge graphs organize personal research notes';

class MockMediaRecorder {
  static latest: MockMediaRecorder | null = null;
  static instanceCount = 0;
  static isTypeSupported = vi.fn((type: string) => type === 'audio/webm;codecs=opus');

  readonly stream: MediaStream;
  readonly mimeType: string;
  state: RecordingState = 'inactive';
  ondataavailable: ((event: BlobEvent) => void) | null = null;
  onstop: (() => void) | null = null;
  onerror: ((event: Event) => void) | null = null;

  constructor(stream: MediaStream, options?: MediaRecorderOptions) {
    this.stream = stream;
    this.mimeType = options?.mimeType ?? 'audio/webm';
    MockMediaRecorder.latest = this;
    MockMediaRecorder.instanceCount += 1;
  }

  start = vi.fn(() => {
    this.state = 'recording';
  });

  stop = vi.fn(() => {
    if (this.state === 'inactive') return;
    this.state = 'inactive';
    const chunk = new Blob([new Uint8Array([1, 2, 3, 4])], { type: this.mimeType });
    this.ondataavailable?.({ data: chunk } as BlobEvent);
    this.onstop?.();
  });
}

function createMockStream() {
  const stopTrack = vi.fn();
  const track = { stop: stopTrack } as unknown as MediaStreamTrack;
  const stream = {
    getTracks: () => [track],
  } as unknown as MediaStream;
  return { stream, stopTrack };
}

function renderChatComposer() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ChatComposer onSubmit={vi.fn()} />
    </QueryClientProvider>,
  );
}

describe('Cross-browser Voice Capture & Honest UX', () => {
  const originalMediaDevices = navigator.mediaDevices;

  beforeEach(() => {
    delete (window as { SpeechRecognition?: unknown }).SpeechRecognition;
    delete (window as { webkitSpeechRecognition?: unknown }).webkitSpeechRecognition;
    MockMediaRecorder.latest = null;
    MockMediaRecorder.instanceCount = 0;
    useAuthStore.getState().setSession({
      access_token: 'voice-jwt-token',
      token_type: 'bearer',
      expires_in: 900,
      user: { id: 'u1', email: 'u1@wikime.dev', display_name: 'User One' },
      workspace: { id: 'w1', org_id: 'o1', name: 'Personal', role: 'owner' },
    });
    vi.stubGlobal('MediaRecorder', MockMediaRecorder);
    vi.stubGlobal('fetch', vi.fn());
    vi.clearAllMocks();
  });

  afterEach(() => {
    Object.defineProperty(navigator, 'mediaDevices', {
      writable: true,
      configurable: true,
      value: originalMediaDevices,
    });
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('transcribeAudio posts multipart FormData with Bearer auth and retries on 401 refresh', async () => {
    const fetchMock = vi
      .mocked(global.fetch)
      .mockResolvedValueOnce(new Response(JSON.stringify({ detail: 'Expired' }), { status: 401 }))
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            access_token: 'refreshed-voice-jwt',
            token_type: 'bearer',
            expires_in: 900,
            user: { id: 'u1', email: 'u1@wikime.dev', display_name: 'User One' },
            workspace: { id: 'w1', org_id: 'o1', name: 'Personal', role: 'owner' },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            text: 'Transcribed voice query',
            language: 'en',
            model: 'whisper-1',
            duration_seconds: 2.1,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      );

    const audio = new Blob([new Uint8Array([1, 2, 3])], { type: 'audio/wav' });
    const result = await transcribeAudio(audio, { language: 'en' });

    expect(result.text).toBe('Transcribed voice query');
    expect(fetchMock).toHaveBeenCalledTimes(3);

    const [firstUrl, firstInit] = fetchMock.mock.calls[0];
    expect(firstUrl).toBe('/api/v1/audio/transcribe');
    expect(firstInit?.method).toBe('POST');
    expect(firstInit?.body).toBeInstanceOf(FormData);
    expect((firstInit?.headers as Headers).get('Authorization')).toBe('Bearer voice-jwt-token');

    const [retryUrl, retryInit] = fetchMock.mock.calls[2];
    expect(retryUrl).toBe('/api/v1/audio/transcribe');
    expect((retryInit?.headers as Headers).get('Authorization')).toBe('Bearer refreshed-voice-jwt');
  });

  it('records via MediaRecorder when window.SpeechRecognition is undefined and inserts transcribed text into ChatComposer', async () => {
    const user = userEvent.setup();
    const { stream, stopTrack } = createMockStream();
    const getUserMedia = vi.fn().mockResolvedValue(stream);

    Object.defineProperty(navigator, 'mediaDevices', {
      writable: true,
      configurable: true,
      value: { getUserMedia },
    });

    vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          text: 'How do I tune pgvector HNSW indexes?',
          language: 'en',
          model: 'whisper-1',
          duration_seconds: 3.4,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    renderChatComposer();

    await user.click(screen.getByRole('button', { name: 'Use voice input' }));

    await waitFor(() => {
      expect(getUserMedia).toHaveBeenCalledWith({ audio: true });
      expect(MockMediaRecorder.latest).not.toBeNull();
    });
    expect(MockMediaRecorder.latest?.start).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole('button', { name: 'Stop voice input' }));

    await waitFor(() => {
      expect(screen.getByRole('textbox', { name: 'Prompt' })).toHaveValue(
        'How do I tune pgvector HNSW indexes?',
      );
    });

    expect(stopTrack).toHaveBeenCalledTimes(1);
    const [fetchUrl, fetchInit] = vi.mocked(global.fetch).mock.calls[0];
    expect(fetchUrl).toBe('/api/v1/audio/transcribe');
    expect(fetchInit?.body).toBeInstanceOf(FormData);
    expect((fetchInit?.body as FormData).get('file')).toBeInstanceOf(Blob);
  });

  it('shows honest error and never emits demo phrase on microphone permission denial', async () => {
    const user = userEvent.setup();
    const deniedErr = Object.assign(new Error('Permission denied'), { name: 'NotAllowedError' });
    const getUserMedia = vi.fn().mockRejectedValue(deniedErr);

    Object.defineProperty(navigator, 'mediaDevices', {
      writable: true,
      configurable: true,
      value: { getUserMedia },
    });

    const onTranscript = vi.fn();
    const onError = vi.fn();

    render(
      <GlyphMoundVoiceInput
        liveMode
        autoStart
        onTranscript={onTranscript}
        onError={onError}
        onCancel={vi.fn()}
      />,
    );

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/permission denied/i);
    expect(onError).toHaveBeenCalledTimes(1);
    expect(onTranscript).not.toHaveBeenCalled();
    expect(screen.queryByText(DEMO_PHRASE)).not.toBeInTheDocument();

    // Retry clears error and attempts getUserMedia again
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(getUserMedia).toHaveBeenCalledTimes(2);
  });

  it('shows honest error and never emits demo phrase when onAudioCapture fails or returns empty text', async () => {
    const user = userEvent.setup();
    const { stream, stopTrack } = createMockStream();
    Object.defineProperty(navigator, 'mediaDevices', {
      writable: true,
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue(stream) },
    });

    const onTranscript = vi.fn();
    const onError = vi.fn();
    const onAudioCapture = vi
      .fn()
      .mockRejectedValueOnce(new Error('Audio transcription service unavailable'))
      .mockResolvedValueOnce('   ');

    render(
      <GlyphMoundVoiceInput
        liveMode
        autoStart
        onAudioCapture={onAudioCapture}
        onTranscript={onTranscript}
        onError={onError}
        onCancel={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(MockMediaRecorder.latest).not.toBeNull();
    });

    await user.click(screen.getByRole('button', { name: 'Stop voice input' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Audio transcription service unavailable');
    expect(onError).toHaveBeenCalledWith('Audio transcription service unavailable');
    expect(onTranscript).not.toHaveBeenCalled();
    expect(stopTrack).toHaveBeenCalled();

    // Retry -> empty transcription result also reports honest error
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => {
      expect(MockMediaRecorder.instanceCount).toBe(2);
      expect(MockMediaRecorder.latest?.start).toHaveBeenCalledTimes(1);
    });
    await user.click(screen.getByRole('button', { name: 'Stop voice input' }));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(/no speech was detected/i);
    });
    expect(onTranscript).not.toHaveBeenCalled();
    expect(screen.queryByText(DEMO_PHRASE)).not.toBeInTheDocument();
  });

  it('stops MediaStream tracks and MediaRecorder cleanly when cancelled in ChatComposer', async () => {
    const user = userEvent.setup();
    const { stream, stopTrack } = createMockStream();
    Object.defineProperty(navigator, 'mediaDevices', {
      writable: true,
      configurable: true,
      value: { getUserMedia: vi.fn().mockResolvedValue(stream) },
    });

    renderChatComposer();
    await user.click(screen.getByRole('button', { name: 'Use voice input' }));

    await waitFor(() => {
      expect(MockMediaRecorder.latest).not.toBeNull();
    });

    await user.click(screen.getByRole('button', { name: 'Cancel voice input' }));

    expect(stopTrack).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('textbox', { name: 'Prompt' })).toHaveValue('');
    expect(toast.error).not.toHaveBeenCalled();
  });

  it('shows honest inline alert in standalone PromptInput when microphone capture is unsupported', async () => {
    const user = userEvent.setup();
    Object.defineProperty(navigator, 'mediaDevices', {
      writable: true,
      configurable: true,
      value: undefined,
    });

    render(<PromptInput />);

    await user.click(screen.getByRole('button', { name: 'Use voice input' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/microphone capture is not supported/i);

    await user.click(screen.getByRole('button', { name: 'Dismiss voice error' }));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('keeps liveMode={false} simulation mode intact', async () => {
    vi.useFakeTimers();
    try {
      const onTranscript = vi.fn();
      render(
        <GlyphMoundVoiceInput
          liveMode={false}
          autoStart
          phrase="Hello world"
          onTranscript={onTranscript}
        />,
      );

      await act(async () => {
        vi.advanceTimersByTime(3000);
      });

      expect(screen.getByText('Hello')).toBeInTheDocument();
      expect(screen.getByText('world')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});
