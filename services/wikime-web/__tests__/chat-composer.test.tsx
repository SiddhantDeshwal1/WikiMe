import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { ChatComposer } from '@/components/chat/ChatComposer';
import { QuickCaptureBar } from '@/components/capture/QuickCaptureBar';
import { DocumentAttachmentTile } from '@/components/ui/ai-chat-input';
import { DEFAULT_CHAT_CAPABILITIES } from '@/lib/apiClient';
import { COMPOSER_COMMAND_HELP, parseComposerCommand } from '@/lib/commands';
import { INGEST_LIMITS } from '@/lib/constants';
import { useAuthStore } from '@/stores/authStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => '/chat',
}));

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
    </QueryClientProvider>,
  );
  return onSubmit;
}

beforeEach(() => {
  useUIStore.setState({
    composerMode: 'chat',
    isThinkModeActive: false,
    modelProfile: 'everyday',
    effort: 'low',
    effortByProfile: { everyday: 'low', reasoning: 'high' },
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

describe('ChatComposer', () => {
  it('starts compact with voice button and expands on focus or typing', async () => {
    const user = userEvent.setup();
    renderComposer();

    const promptRoot = document.querySelector('[data-state]');
    const input = screen.getByRole('textbox', { name: 'Prompt' });

    expect(promptRoot).toHaveAttribute('data-state', 'compact');
    expect(promptRoot).toHaveStyle({ maxWidth: '640px' });
    expect(screen.getByRole('button', { name: 'Use voice input' })).toBeInTheDocument();

    // Expands on focus
    await user.click(input);
    expect(promptRoot).toHaveAttribute('data-state', 'expanded');
    expect(promptRoot).toHaveStyle({ maxWidth: '960px' });

    // Collapses back when blurred empty, then expands on typing
    fireEvent.blur(input, { relatedTarget: null });
    expect(promptRoot).toHaveAttribute('data-state', 'compact');

    await user.type(input, 'PgBouncer notes');
    expect(promptRoot).toHaveAttribute('data-state', 'expanded');
    expect(promptRoot).toHaveStyle({ maxWidth: '960px' });
  });

  it('morphs action button to Send prompt when typing and submits trimmed text via Enter or click', async () => {
    const user = userEvent.setup();
    const onSubmit = renderComposer();
    const input = screen.getByRole('textbox', { name: 'Prompt' });

    await user.type(input, '  What did I save about pgvector?  ');
    const sendBtn = screen.getByRole('button', { name: 'Send prompt' });
    expect(sendBtn).toBeEnabled();

    await user.keyboard('{Enter}');
    expect(onSubmit).toHaveBeenNthCalledWith(1, {
      text: 'What did I save about pgvector?',
      modelProfile: 'everyday',
      effort: 'low',
      attachments: [],
    });
    expect(input).toHaveValue('');
    expect(screen.getByRole('button', { name: 'Use voice input' })).toBeInTheDocument();

    await user.type(input, '  Explain transaction pooling  ');
    await user.click(screen.getByRole('button', { name: 'Send prompt' }));
    expect(onSubmit).toHaveBeenNthCalledWith(2, {
      text: 'Explain transaction pooling',
      modelProfile: 'everyday',
      effort: 'low',
      attachments: [],
    });
    expect(input).toHaveValue('');
  });

  it('opens model dropdown listbox, selects Nemotron 3.5 Super VL 120B with per-profile effort memory, and closes on selection or Escape', async () => {
    const user = userEvent.setup();
    renderComposer();

    await user.click(screen.getByRole('textbox', { name: 'Prompt' }));

    const trigger = screen.getByRole('button', {
      name: 'Select model (Nemotron 3.5 Lightning 30B)',
    });
    expect(trigger).toHaveAttribute('aria-expanded', 'false');

    await user.click(trigger);
    expect(trigger).toHaveAttribute('aria-expanded', 'true');
    const modelList = screen.getByRole('listbox', { name: 'Select model' });
    expect(modelList).toBeInTheDocument();
    expect(modelList.querySelectorAll('img[src*="brands/nvidia.svg"]')).toHaveLength(2);

    // Selecting Deep reasoning for the first time defaults effort to High
    await user.click(screen.getByRole('option', { name: 'Nemotron 3.5 Super VL 120B' }));
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Select model (Nemotron 3.5 Super VL 120B)' }),
    ).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByRole('button', { name: 'Cycle effort level (High)' })).toBeInTheDocument();

    // Change reasoning effort to Medium, switch back to Everyday (remembers Low), then back to Deep reasoning (remembers Medium)
    await user.click(screen.getByRole('button', { name: 'Cycle effort level (High)' }));
    await user.click(screen.getByRole('button', { name: 'Cycle effort level (Low)' }));
    expect(screen.getByRole('button', { name: 'Cycle effort level (Medium)' })).toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Select model (Nemotron 3.5 Super VL 120B)' }),
    );
    await user.click(screen.getByRole('option', { name: 'Nemotron 3.5 Lightning 30B' }));
    expect(screen.getByRole('button', { name: 'Cycle effort level (Low)' })).toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Select model (Nemotron 3.5 Lightning 30B)' }),
    );
    await user.click(screen.getByRole('option', { name: 'Nemotron 3.5 Super VL 120B' }));
    expect(screen.getByRole('button', { name: 'Cycle effort level (Medium)' })).toBeInTheDocument();

    await user.click(
      screen.getByRole('button', { name: 'Select model (Nemotron 3.5 Super VL 120B)' }),
    );
    expect(screen.getByRole('listbox', { name: 'Select model' })).toBeInTheDocument();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Select model (Nemotron 3.5 Super VL 120B)' }),
    ).toBeInTheDocument();
  });

  it('keeps an unavailable model disabled in the updated menu', async () => {
    const user = userEvent.setup();
    renderComposer({
      capabilities: {
        ...DEFAULT_CHAT_CAPABILITIES,
        models: DEFAULT_CHAT_CAPABILITIES.models.map((model) =>
          model.id === 'reasoning'
            ? { ...model, enabled: false, unavailable_reason: 'Temporarily unavailable' }
            : model,
        ),
      },
    });
    await user.click(screen.getByRole('textbox', { name: 'Prompt' }));
    await user.click(
      screen.getByRole('button', { name: 'Select model (Nemotron 3.5 Lightning 30B)' }),
    );
    const unavailable = screen.getByRole('option', {
      name: /Nemotron 3.5 Super VL 120B.*Temporarily unavailable/,
    });
    expect(unavailable).toBeDisabled();
    expect(unavailable).toHaveAttribute('aria-disabled', 'true');
  });

  it('cycles effort level Low -> Medium -> High -> Low and shows effort tooltip text', async () => {
    const user = userEvent.setup();
    renderComposer();

    await user.click(screen.getByRole('textbox', { name: 'Prompt' }));

    const effortBtn = screen.getByRole('button', { name: 'Cycle effort level (Low)' });
    expect(effortBtn).toHaveAttribute(
      'title',
      'Controls reasoning depth and token budget for substantive answers',
    );

    await user.click(effortBtn);
    expect(screen.getByRole('button', { name: 'Cycle effort level (Medium)' })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Cycle effort level (Medium)' }));
    expect(screen.getByRole('button', { name: 'Cycle effort level (High)' })).toBeInTheDocument();
    expect(useUIStore.getState().isThinkModeActive).toBe(true);

    await user.click(screen.getByRole('button', { name: 'Cycle effort level (High)' }));
    expect(screen.getByRole('button', { name: 'Cycle effort level (Low)' })).toBeInTheDocument();
    expect(useUIStore.getState().isThinkModeActive).toBe(false);
  });

  it('supports Phase 6 document/code attachments (including Dockerfile and Makefile) and rejects unsupported images with clear error', async () => {
    const user = userEvent.setup({ applyAccept: false });
    renderComposer();

    const fileInput = screen.getByLabelText('Attach files');
    expect(fileInput).toHaveAttribute('accept', INGEST_LIMITS.ACCEPT_ATTR);

    // Unsupported image file shows clear error alert/toast and is not silently dropped
    const imageFile = new File(['png-bytes'], 'diagram.png', { type: 'image/png' });
    await user.upload(fileInput, imageFile);
    expect(await screen.findByRole('alert')).toHaveTextContent(/unsupported file "diagram\.png"/i);
    expect(toast.error).toHaveBeenCalledWith(
      expect.stringMatching(/unsupported file "diagram\.png"/i),
    );

    // Supported text, Python, and extensionless Dockerfile attach cleanly as DocumentAttachmentTiles
    const pyFile = new File(['def hello():\n    pass\n'], 'main.py', { type: 'text/x-python' });
    const dockerFile = new File(['FROM node:22-alpine\n'], 'Dockerfile', { type: '' });
    await user.upload(fileInput, [pyFile, dockerFile]);

    expect(screen.getByText('main.py')).toBeInTheDocument();
    expect(screen.getByText('PY')).toBeInTheDocument();
    expect(screen.getByText('Dockerfile')).toBeInTheDocument();
    expect(screen.getByText('DOCKERFILE')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Remove main.py' }));
    expect(screen.queryByText('main.py')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Remove Dockerfile' }));
    await waitFor(() => {
      expect(screen.queryByText('Dockerfile')).not.toBeInTheDocument();
    });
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

  it('ignores persisted upload composerMode, keeps Ask anything... placeholder, and submits chat queries via onSubmit', async () => {
    const user = userEvent.setup();
    useUIStore.setState({ composerMode: 'upload' });
    const fetchMock = vi.mocked(global.fetch);
    const onSubmit = renderComposer();

    const input = screen.getByPlaceholderText('Ask anything...');
    expect(input).toBeInTheDocument();

    await user.type(input, 'Summarize my saved notes');
    await user.keyboard('{Enter}');

    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith({
      text: 'Summarize my saved notes',
      modelProfile: 'everyday',
      effort: 'low',
      attachments: [],
    });
    expect(fetchMock).not.toHaveBeenCalled();
    expect(input).toHaveValue('');
  });

  it('handles /upload <text> via /api/v1/ingest with draft retention on 503, triggers inline upload entry on bare /upload, and shows help toast on /unknown', async () => {
    const user = userEvent.setup();
    const onEnterUploadEntry = vi.fn();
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

    const onSubmit = renderComposer({ onEnterUploadEntry });
    const input = screen.getByRole('textbox', { name: 'Prompt' });

    // 202 Accepted clears draft after /upload <text>
    await user.type(input, '/upload PgBouncer transaction pooling note');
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
      expect(input).toHaveValue('');
    });
    expect(toast.success).toHaveBeenCalledWith('1 source received for processing.');
    expect(onSubmit).not.toHaveBeenCalled();

    // 503 failure retains draft text
    await user.type(input, '/upload Unsaved note draft');
    await user.keyboard('{Enter}');

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });
    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('Storage temporarily unavailable');
    });
    expect(input).toHaveValue('/upload Unsaved note draft');

    // Empty /upload enters inline upload entry instead of opening Quick Capture or hitting backend
    await user.clear(input);
    await user.type(input, '/upload');
    await user.keyboard('{Enter}');

    expect(onEnterUploadEntry).toHaveBeenCalledTimes(1);
    expect(useUIStore.getState().isQuickCaptureOpen).toBe(false);
    expect(input).toHaveValue('');
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(onSubmit).not.toHaveBeenCalled();

    // Unrecognized slash command shows toast.info help and preserves input
    await user.type(input, '/unknown foo');
    await user.keyboard('{Enter}');

    expect(toast.info).toHaveBeenCalledWith(COMPOSER_COMMAND_HELP);
    expect(input).toHaveValue('/unknown foo');
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('routes attached files through submitIngest, retains text and files on failure, and clears on 202 acceptance', async () => {
    const user = userEvent.setup({ applyAccept: false });
    const fetchMock = vi
      .mocked(global.fetch)
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'Upload failed temporarily' }), {
          status: 503,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            ingest_id: 'ing_file_1',
            job_id: 'job_file_1',
            status: 'QUEUED',
            review_revision: 1,
            message: 'Upload received—processing.',
          }),
          { status: 202, headers: { 'Content-Type': 'application/json' } },
        ),
      );
    const onSubmit = renderComposer();

    const fileInput = screen.getByLabelText('Attach files');
    const tsFile = new File(['export const ok = true;\n'], 'check.ts', {
      type: 'text/typescript',
    });
    await user.upload(fileInput, tsFile);

    const input = screen.getByRole('textbox', { name: 'Prompt' });
    await user.type(input, 'Save this TypeScript module');
    await user.click(screen.getByRole('button', { name: 'Send prompt' }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
    expect(onSubmit).not.toHaveBeenCalled();
    // Preserved after failure
    expect(input).toHaveValue('Save this TypeScript module');
    expect(screen.getByText('check.ts')).toBeInTheDocument();

    // Retry succeeds -> clears text and file tile
    await user.click(screen.getByRole('button', { name: 'Send prompt' }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });
    await waitFor(() => {
      expect(input).toHaveValue('');
    });
    await waitFor(() => {
      expect(screen.queryByText('check.ts')).not.toBeInTheDocument();
    });
  });

  it('DocumentAttachmentTile renders filename, extension, and formatted size without inventing img previews', async () => {
    const user = userEvent.setup();
    const onRemove = vi.fn();
    const docFile = new File([new Uint8Array(2048)], 'architecture-spec.pdf', {
      type: 'application/pdf',
    });

    const { container } = render(<DocumentAttachmentTile file={docFile} onRemove={onRemove} />);

    expect(screen.getByText('architecture-spec.pdf')).toBeInTheDocument();
    expect(screen.getByText('PDF')).toBeInTheDocument();
    expect(screen.getByText('2.0 KB')).toBeInTheDocument();
    expect(container.querySelectorAll('img')).toHaveLength(0);

    await user.click(screen.getByRole('button', { name: 'Remove architecture-spec.pdf' }));
    expect(onRemove).toHaveBeenCalledTimes(1);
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
