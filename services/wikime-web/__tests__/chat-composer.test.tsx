import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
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
  it('starts as a compact pill with the submit button disabled', () => {
    renderComposer();
    expect(screen.getByRole('textbox')).toBeInTheDocument();
    expect(document.querySelector('form')).toHaveAttribute('data-state', 'compact');
    expect(screen.getByRole('button', { name: 'Send message' })).toBeDisabled();
  });

  it('enables submit with text, submits on Enter and clears the draft', async () => {
    const user = userEvent.setup();
    const onSubmit = renderComposer();
    const input = screen.getByRole('textbox');
    await user.type(input, 'What did I save about pgvector?');
    expect(screen.getByRole('button', { name: 'Send message' })).toBeEnabled();
    await user.keyboard('{Enter}');
    expect(onSubmit).toHaveBeenCalledWith('What did I save about pgvector?');
    expect(input).toHaveValue('');
  });

  it('treats /uploading as ordinary chat text rather than /upload', async () => {
    const user = userEvent.setup();
    const onSubmit = renderComposer();
    const input = screen.getByRole('textbox');
    await user.type(input, '/uploading docs to test');
    await user.keyboard('{Enter}');
    expect(onSubmit).toHaveBeenCalledWith('/uploading docs to test');
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it('shows inline command help for unknown leading /cmd and never submits', async () => {
    const user = userEvent.setup();
    const onSubmit = renderComposer();
    const input = screen.getByRole('textbox');
    await user.type(input, '/search pgvector');
    await user.keyboard('{Enter}');
    expect(onSubmit).not.toHaveBeenCalled();
    expect(global.fetch).not.toHaveBeenCalled();
    expect(screen.getByRole('alert')).toHaveTextContent(/unknown command "\/search"/i);
    expect(input).toHaveValue('/search pgvector');
  });

  it('grows into a card on Shift+Enter and keeps the newline', async () => {
    const user = userEvent.setup();
    const onSubmit = renderComposer();
    await user.type(screen.getByRole('textbox'), 'line one{Shift>}{Enter}{/Shift}line two');
    expect(document.querySelector('form')).toHaveAttribute('data-state', 'expanded');
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Expand composer' })).toBeInTheDocument();
  });

  it('switches to Upload mode via keyboard and normalizes legacy capture mode', async () => {
    const user = userEvent.setup();
    renderComposer();
    const chatTab = screen.getByRole('tab', { name: 'Chat' });
    chatTab.focus();
    await user.keyboard('{ArrowRight}');
    expect(useUIStore.getState().composerMode).toBe('upload');
    expect(screen.getByRole('tab', { name: 'Upload' })).toHaveFocus();
    expect(
      screen.getByPlaceholderText(
        'Paste a link, jot a note, or attach files (.txt, .md, .pdf, .docx)',
      ),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Upload to knowledge base' })).toBeInTheDocument();

    useUIStore.getState().setComposerMode('capture');
    expect(useUIStore.getState().composerMode).toBe('upload');
  });

  it('switches into Upload mode when bare /upload is submitted with no text or files', async () => {
    const user = userEvent.setup();
    const onSubmit = renderComposer();
    const input = screen.getByRole('textbox');
    await user.type(input, '/upload');
    await user.keyboard('{Enter}');
    expect(useUIStore.getState().composerMode).toBe('upload');
    expect(onSubmit).not.toHaveBeenCalled();
    expect(input).toHaveValue('');
  });

  it('supports file-only upload via FormData and clears draft only after 202 Accepted', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.mocked(global.fetch).mockResolvedValueOnce(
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
    );

    renderComposer();
    const pdf = new File(['%PDF-1.4 content'], 'architecture.pdf', { type: 'application/pdf' });
    await user.upload(screen.getByTestId('composer-file-input'), pdf);

    expect(screen.getByText('architecture.pdf')).toBeInTheDocument();
    expect(document.querySelector('form')).toHaveAttribute('data-state', 'expanded');

    await user.click(screen.getByRole('button', { name: 'Upload to knowledge base' }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/v1/ingest');
    expect(init?.method).toBe('POST');
    expect(init?.body).toBeInstanceOf(FormData);
    const formData = init?.body as FormData;
    expect(formData.getAll('files')).toHaveLength(1);
    expect((init?.headers as Headers).get('Idempotency-Key')).toBeTruthy();

    await waitFor(() => {
      expect(screen.queryByText('architecture.pdf')).not.toBeInTheDocument();
    });
    expect(toast.success).toHaveBeenCalledWith('Upload received—processing.');
  });

  it('retains text and file drafts when upload submission fails', async () => {
    const user = userEvent.setup();
    vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Storage temporarily unavailable' }), {
        status: 503,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    renderComposer();
    const input = screen.getByRole('textbox');
    await user.type(input, '/upload Important architecture notes');
    const md = new File(['# Notes'], 'notes.md', { type: 'text/markdown' });
    await user.upload(screen.getByTestId('composer-file-input'), md);

    await user.click(screen.getByRole('button', { name: 'Upload to knowledge base' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('Storage temporarily unavailable');
    expect(input).toHaveValue('/upload Important architecture notes');
    expect(screen.getByText('notes.md')).toBeInTheDocument();
    expect(toast.success).not.toHaveBeenCalled();
  });

  it('enforces max 5 files, 10 MiB per-file, 25 MiB total, and allowed extensions', async () => {
    const user = userEvent.setup({ applyAccept: false });
    renderComposer();

    // Unsupported extension
    const badFile = new File(['x'], 'image.png', { type: 'image/png' });
    await user.upload(screen.getByTestId('composer-file-input'), badFile);
    expect(screen.getByRole('alert')).toHaveTextContent(/unsupported file "image.png"/i);

    // > 5 files
    const sixFiles = Array.from(
      { length: 6 },
      (_, i) => new File(['hi'], `doc${i}.txt`, { type: 'text/plain' }),
    );
    await user.upload(screen.getByTestId('composer-file-input'), sixFiles);
    expect(screen.getByRole('alert')).toHaveTextContent(/at most 5 files/i);

    // > 10 MiB single file
    const bigFile = new File(['a'], 'huge.pdf', { type: 'application/pdf' });
    Object.defineProperty(bigFile, 'size', { value: 11 * 1024 * 1024 });
    await user.upload(screen.getByTestId('composer-file-input'), bigFile);
    expect(screen.getByRole('alert')).toHaveTextContent(/exceeds the 10 MiB per-file limit/i);

    // > 25 MiB combined (three 9 MiB files = 27 MiB)
    const combinedOversize = [1, 2, 3].map((idx) => {
      const f = new File(['x'], `part${idx}.txt`, { type: 'text/plain' });
      Object.defineProperty(f, 'size', { value: 9 * 1024 * 1024 });
      return f;
    });
    await user.upload(screen.getByTestId('composer-file-input'), combinedOversize);
    expect(screen.getByRole('alert')).toHaveTextContent(/exceeds the 25 MiB total upload limit/i);
  });

  it('renders Stop generation button while streaming and reflects Think mode', async () => {
    const user = userEvent.setup();
    const onStop = vi.fn();
    useUIStore.setState({ isThinkModeActive: true });
    renderComposer({ isStreaming: true, onStopGeneration: onStop });

    expect(screen.getByRole('button', { name: 'Reasoning mode: Think' })).toBeInTheDocument();
    const stopBtn = screen.getByRole('button', { name: 'Stop generation' });
    await user.click(stopBtn);
    expect(onStop).toHaveBeenCalledTimes(1);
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
