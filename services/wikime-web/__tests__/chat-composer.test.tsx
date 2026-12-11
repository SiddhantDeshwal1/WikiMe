import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { ChatComposer } from '@/components/chat/ChatComposer';
import { ModeSwitcher } from '@/components/chat/ModeSwitcher';
import { QuickCaptureBar } from '@/components/capture/QuickCaptureBar';
import { parseComposerCommand } from '@/lib/commands';
import { useAuthStore } from '@/stores/authStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}));

interface MockSpeechRecognitionResult {
  readonly isFinal: boolean;
  readonly length: number;
  item(index: number): { readonly transcript: string; readonly confidence: number };
  [index: number]: { readonly transcript: string; readonly confidence: number };
}

interface MockSpeechRecognitionEvent extends Event {
  readonly resultIndex: number;
  readonly results: {
    readonly length: number;
    item(index: number): MockSpeechRecognitionResult;
    [index: number]: MockSpeechRecognitionResult;
  };
}

class MockSpeechRecognition extends EventTarget {
  static latest: MockSpeechRecognition | null = null;
  continuous = false;
  interimResults = false;
  lang = 'en-US';
  onresult: ((event: MockSpeechRecognitionEvent) => void) | null = null;
  onerror: ((event: Event & { readonly error: string }) => void) | null = null;
  onend: (() => void) | null = null;

  constructor() {
    super();
    MockSpeechRecognition.latest = this;
  }

  start = vi.fn();
  stop = vi.fn(() => {
    this.onend?.();
  });
  abort = vi.fn();

  emitFinalTranscript(transcript: string): void {
    const result: MockSpeechRecognitionResult = {
      isFinal: true,
      length: 1,
      item: () => ({ transcript, confidence: 0.98 }),
      0: { transcript, confidence: 0.98 },
    };
    const event = Object.assign(new Event('result'), {
      resultIndex: 0,
      results: {
        length: 1,
        item: () => result,
        0: result,
      },
    }) as MockSpeechRecognitionEvent;
    this.onresult?.(event);
  }
}

function renderComposer(props?: Partial<React.ComponentProps<typeof ChatComposer>>) {
  const onSubmit = props?.onSubmit ?? vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ChatComposer {...props} onSubmit={onSubmit} />
      <ModeSwitcher />
    </QueryClientProvider>,
  );
  return onSubmit;
}

beforeEach(() => {
  useUIStore.setState({
    composerMode: 'chat',
    isThinkModeActive: false,
    isQuickCaptureOpen: false,
  });
  useIngestStore.getState().resetIngests();
  useAuthStore.getState().setSession({
    access_token: 'tok',
    token_type: 'bearer',
    expires_in: 900,
    user: { id: 'u1', email: 'u1@wikime.dev', display_name: 'User One' },
    workspace: { id: 'w1', org_id: 'o1', name: 'Personal', role: 'owner' },
  });
  vi.stubGlobal('fetch', vi.fn());
  vi.clearAllMocks();
});

afterEach(() => {
  delete (window as { SpeechRecognition?: unknown }).SpeechRecognition;
  MockSpeechRecognition.latest = null;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('parseComposerCommand', () => {
  it('recognizes /upload only at start followed by whitespace or end of input', () => {
    expect(parseComposerCommand('/upload')).toEqual({ kind: 'upload', text: '' });
    expect(parseComposerCommand('  /upload   https://example.com  ')).toEqual({
      kind: 'upload',
      text: 'https://example.com',
    });
    expect(parseComposerCommand('/upload\nline 1\nline 2')).toEqual({
      kind: 'upload',
      text: 'line 1\nline 2',
    });
  });

  it('treats /uploading as ordinary chat text', () => {
    expect(parseComposerCommand('/uploading notes right now')).toEqual({
      kind: 'chat',
      text: '/uploading notes right now',
    });
    expect(parseComposerCommand('/uploading')).toEqual({
      kind: 'chat',
      text: '/uploading',
    });
  });

  it('returns unknown_command for unrecognized leading slash commands', () => {
    const parsed = parseComposerCommand('/unknown something');
    expect(parsed.kind).toBe('unknown_command');
    if (parsed.kind === 'unknown_command') {
      expect(parsed.command).toBe('/unknown');
      expect(parsed.helpText).toContain('/upload');
    }
  });
});

describe('ChatComposer & ModeSwitcher', () => {
  it('starts compact with voice button and expands on focus or typing', async () => {
    const user = userEvent.setup();
    renderComposer();

    const promptRoot = document.querySelector('[data-state]');
    const input = screen.getByRole('textbox', { name: 'Prompt' });

    expect(promptRoot).toHaveAttribute('data-state', 'compact');
    expect(promptRoot).toHaveStyle({ maxWidth: '320px' });
    expect(screen.getByRole('button', { name: 'Use voice input' })).toBeInTheDocument();

    // Expands on focus
    await user.click(input);
    expect(promptRoot).toHaveAttribute('data-state', 'expanded');
    expect(promptRoot).toHaveStyle({ maxWidth: '480px' });

    // Collapses back when blurred empty, then expands on typing
    fireEvent.blur(input, { relatedTarget: null });
    expect(promptRoot).toHaveAttribute('data-state', 'compact');

    await user.type(input, 'PgBouncer notes');
    expect(promptRoot).toHaveAttribute('data-state', 'expanded');
    expect(promptRoot).toHaveStyle({ maxWidth: '480px' });
  });

  it('morphs action button to Send prompt when typing and submits trimmed text via Enter or click', async () => {
    const user = userEvent.setup();
    const onSubmit = renderComposer();
    const input = screen.getByRole('textbox', { name: 'Prompt' });

    await user.type(input, '  What did I save about pgvector?  ');
    const sendBtn = screen.getByRole('button', { name: 'Send prompt' });
    expect(sendBtn).toBeEnabled();

    await user.keyboard('{Enter}');
    expect(onSubmit).toHaveBeenNthCalledWith(1, 'What did I save about pgvector?');
    expect(input).toHaveValue('');
    expect(screen.getByRole('button', { name: 'Use voice input' })).toBeInTheDocument();

    await user.type(input, '  Explain transaction pooling  ');
    await user.click(screen.getByRole('button', { name: 'Send prompt' }));
    expect(onSubmit).toHaveBeenNthCalledWith(2, 'Explain transaction pooling');
    expect(input).toHaveValue('');
  });

  it('opens model dropdown listbox, selects Opus 4.8 and Gemini 3.5 Flash, and closes on selection or Escape', async () => {
    const user = userEvent.setup();
    renderComposer();

    await user.click(screen.getByRole('textbox', { name: 'Prompt' }));

    const trigger = screen.getByRole('button', { name: 'Select model (GPT 5.5)' });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');

    await user.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByRole('listbox', { name: 'Select model' })).toBeInTheDocument();

    await user.click(screen.getByRole('option', { name: 'Opus 4.8' }));
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Select model (Opus 4.8)' })).toHaveAttribute(
      'aria-expanded',
      'false',
    );

    await user.click(screen.getByRole('button', { name: 'Select model (Opus 4.8)' }));
    await user.click(screen.getByRole('option', { name: 'Gemini 3.5 Flash' }));
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Select model (Gemini 3.5 Flash)' }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Select model (Gemini 3.5 Flash)' }));
    expect(screen.getByRole('listbox', { name: 'Select model' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Select model (Gemini 3.5 Flash)' }),
    ).toBeInTheDocument();
  });

  it('cycles effort level Medium -> Max Effort -> Low -> Medium', async () => {
    const user = userEvent.setup();
    renderComposer();

    await user.click(screen.getByRole('textbox', { name: 'Prompt' }));

    await user.click(screen.getByRole('button', { name: 'Cycle effort level (Medium)' }));
    expect(
      screen.getByRole('button', { name: 'Cycle effort level (Max Effort)' }),
    ).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Cycle effort level (Max Effort)' }));
    expect(screen.getByRole('button', { name: 'Cycle effort level (Low)' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Cycle effort level (Low)' }));
    expect(screen.getByRole('button', { name: 'Cycle effort level (Medium)' })).toBeInTheDocument();
  });

  it('supports image attachments preview modal and removal while ignoring non-image files', async () => {
    const user = userEvent.setup({ applyAccept: false });
    renderComposer();

    const fileInput = screen.getByLabelText('Upload image attachments');
    expect(fileInput).toHaveAttribute('accept', 'image/*');

    // Non-image files are ignored
    const textFile = new File(['hello'], 'notes.txt', { type: 'text/plain' });
    await user.upload(fileInput, textFile);
    expect(screen.queryByRole('button', { name: 'Preview notes.txt' })).not.toBeInTheDocument();

    // Image file shows preview thumbnail
    const imageFile = new File(['png-bytes'], 'diagram.png', { type: 'image/png' });
    await user.upload(fileInput, imageFile);

    const previewBtn = screen.getByRole('button', { name: 'Preview diagram.png' });
    expect(previewBtn).toBeInTheDocument();

    // Opening thumbnail opens AttachmentGalleryModal and Escape closes it
    await user.click(previewBtn);
    const modal = screen.getByRole('dialog', { name: 'Image preview: diagram.png' });
    expect(modal).toBeInTheDocument();

    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    // Removing removes the thumbnail
    await user.click(screen.getByRole('button', { name: 'Remove diagram.png' }));
    expect(screen.queryByRole('button', { name: 'Preview diagram.png' })).not.toBeInTheDocument();
  });

  it('morphs inline into GlyphMoundVoiceInput, cancels back to PromptInput, and populates transcript via SpeechRecognition', async () => {
    const user = userEvent.setup();
    Object.defineProperty(window, 'SpeechRecognition', {
      writable: true,
      configurable: true,
      value: MockSpeechRecognition,
    });

    renderComposer();

    // Morph to inline GlyphMoundVoiceInput
    await user.click(screen.getByRole('button', { name: 'Use voice input' }));
    expect(document.querySelector('[data-variant="glyph"]')).toBeInTheDocument();
    const cancelBtn = screen.getByRole('button', { name: 'Cancel voice input' });
    expect(cancelBtn).toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: 'Prompt' })).not.toBeInTheDocument();

    // Cancel closes back to PromptInput
    await user.click(cancelBtn);
    expect(screen.queryByRole('button', { name: 'Cancel voice input' })).not.toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Prompt' })).toBeInTheDocument();

    // Trigger SpeechRecognition transcript and finish voice session
    await user.click(screen.getByRole('button', { name: 'Use voice input' }));
    expect(MockSpeechRecognition.latest).not.toBeNull();
    expect(MockSpeechRecognition.latest?.start).toHaveBeenCalledTimes(1);

    act(() => {
      MockSpeechRecognition.latest?.emitFinalTranscript('Summarize my pgvector notes');
    });

    await user.click(screen.getByRole('button', { name: 'Stop voice input' }));

    await waitFor(
      () => {
        expect(screen.getByRole('textbox', { name: 'Prompt' })).toHaveValue(
          'Summarize my pgvector notes',
        );
      },
      { timeout: 2000 },
    );
  });

  it('renders Stop generation button while streaming and invokes onStopGeneration on click', async () => {
    const user = userEvent.setup();
    const onStop = vi.fn();
    renderComposer({ isStreaming: true, onStopGeneration: onStop });

    const stopBtn = screen.getByRole('button', { name: 'Stop generation' });
    await user.click(stopBtn);
    expect(onStop).toHaveBeenCalledTimes(1);
  });

  it('switches to Upload mode via ModeSwitcher keyboard navigation, calls /api/v1/ingest, and retains draft on 503 failure', async () => {
    const user = userEvent.setup();
    const fetchMock = vi
      .mocked(global.fetch)
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ingest_id: 'ing_1',
            job_id: 'job_1',
            status: 'QUEUED',
            review_revision: 1,
            message: 'Upload received—processing.',
          }),
          { status: 202, headers: { 'Content-Type': 'application/json' } },
        ),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'Storage temporarily unavailable' }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' },
        }),
      );

    renderComposer();

    const chatTab = screen.getByRole('tab', { name: 'Chat' });
    chatTab.focus();
    await user.keyboard('{ArrowRight}');

    expect(useUIStore.getState().composerMode).toBe('upload');
    expect(screen.getByRole('tab', { name: 'Upload' })).toHaveFocus();

    const uploadInput = screen.getByPlaceholderText('Save a note or thought...');
    expect(uploadInput).toBeInTheDocument();

    // 202 Accepted clears draft after upload
    await user.type(uploadInput, 'PgBouncer transaction pooling note');
    await user.keyboard('{Enter}');

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/v1/ingest');
    expect(init?.method).toBe('POST');
    expect(init?.body).toBeInstanceOf(FormData);
    expect((init?.body as FormData).get('text')).toBe('PgBouncer transaction pooling note');

    await waitFor(() => {
      expect(uploadInput).toHaveValue('');
    });
    expect(toast.success).toHaveBeenCalledWith('Upload received—processing.');

    // 503 failure retains draft text
    await user.type(uploadInput, 'Unsaved note draft');
    await user.keyboard('{Enter}');

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });
    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('Storage temporarily unavailable');
    });
    expect(uploadInput).toHaveValue('Unsaved note draft');
  });
});

describe('QuickCaptureBar', () => {
  it('routes through submitIngest and never shows fake Saved toast or clears draft on failure', async () => {
    const user = userEvent.setup();
    vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Service offline' }), {
        status: 503,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={client}>
        <QuickCaptureBar isOpen={true} onOpenChange={vi.fn()} />
      </QueryClientProvider>,
    );

    const input = screen.getByLabelText('Paste link or note');
    await user.type(input, 'https://docs.python.org/3/');
    await user.click(screen.getByRole('button', { name: /upload/i }));

    expect(await screen.findByRole('alert')).toHaveTextContent(/upload failed/i);
    expect(toast.success).not.toHaveBeenCalled();
    expect(input).toHaveValue('https://docs.python.org/3/');
  });
});
