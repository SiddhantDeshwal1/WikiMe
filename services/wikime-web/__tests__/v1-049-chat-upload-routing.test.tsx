import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import ChatDetailPage from '@/app/(dashboard)/chat/[chatId]/page';
import { QuickCaptureBar } from '@/components/capture/QuickCaptureBar';
import { ChatWorkspace } from '@/components/chat/ChatWorkspace';
import { TriageDashboard } from '@/components/triage/TriageDashboard';
import { isAcceptedIngestFile, validateIngestFiles } from '@/lib/commands';
import { getIngestDisplay, isValidChatIdentifier } from '@/lib/ingestDisplay';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';

const mockPush = vi.fn();
const mockReplace = vi.fn();
let mockParams: Record<string, string> = {};

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: mockPush, replace: mockReplace }),
  usePathname: () => '/chat',
  useParams: () => mockParams,
}));

beforeAll(() => {
  if (typeof globalThis.ResizeObserver === 'undefined') {
    globalThis.ResizeObserver = class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
  }
  if (typeof Element.prototype.scrollIntoView !== 'function') {
    Element.prototype.scrollIntoView = vi.fn();
  }
});

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return {
    queryClient,
    wrapper: ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    ),
  };
}

describe('V1_049 Phase 6 file validation and public ingest display mapping', () => {
  it.each([
    ['main.py', 'text/x-python'],
    ['component.tsx', 'text/plain'],
    ['schema.json', 'application/json'],
    ['deploy.yaml', 'text/yaml'],
    ['README.md', 'text/markdown'],
    ['architecture.pdf', 'application/pdf'],
    ['spec.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
    ['Dockerfile', ''],
    ['Makefile', 'text/plain'],
    ['dockerfile', ''],
  ])('accepts Phase 6 source file %s', (filename, mime) => {
    const file = new File(['hello'], filename, { type: mime });
    expect(isAcceptedIngestFile(file)).toBe(true);
    const result = validateIngestFiles([file]);
    expect(result.accepted).toHaveLength(1);
    expect(result.error).toBeNull();
  });

  it.each([
    ['diagram.png', 'image/png'],
    ['photo.jpg', 'image/jpeg'],
    ['archive.zip', 'application/zip'],
    ['binary.exe', 'application/octet-stream'],
  ])('rejects unsupported file %s with a clear error message', (filename, mime) => {
    const file = new File(['bytes'], filename, { type: mime });
    expect(isAcceptedIngestFile(file)).toBe(false);
    const result = validateIngestFiles([file]);
    expect(result.accepted).toHaveLength(0);
    expect(result.error).toMatch(/unsupported file/i);
  });

  it('maps raw backend ingest statuses into public stage labels without leaking enums', () => {
    const queued = getIngestDisplay({ status: 'QUEUED', failure: null });
    expect(queued.displayStage).toBe('Parsing');
    expect(queued.displayMessage).toBe('Preparing your review');

    const awaiting = getIngestDisplay({ status: 'AWAITING_REVIEW', failure: null });
    expect(awaiting.displayStage).toBe('Review');

    const indexing = getIngestDisplay({ status: 'INDEXING', failure: null });
    expect(indexing.displayStage).toBe('Saving…');

    const indexed = getIngestDisplay({ status: 'INDEXED', failure: null });
    expect(indexed.displayStage).toBe('Done');
    expect(indexed.displayMessage).toBe('Done — saved to memory and available for questions');

    const failed = getIngestDisplay({ status: 'FAILED', failure: null });
    expect(failed.displayStage).toBe('Could not finish');
  });
});

describe('V1_049 ChatWorkspace /upload lifecycle & /chat/[chatId] routing', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockParams = {};
    useChatStore.getState().resetChat();
    useIngestStore.getState().resetIngests();
    useUIStore.setState({
      isIncognitoMode: false,
      isThinkModeActive: false,
      modelProfile: 'everyday',
      effort: 'low',
      effortByProfile: { everyday: 'low', reasoning: 'high' },
    });
    useAuthStore.setState({
      isAuthenticated: true,
      userId: 'usr_1',
      email: 'user@example.com',
      preferredModelProfile: 'everyday',
      preferredEffortEveryday: 'low',
      preferredEffortReasoning: 'high',
    });
    window.history.replaceState(null, '', '/chat');
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('clears an accepted chat query before the response finishes', async () => {
    const user = userEvent.setup();
    const { wrapper } = createWrapper();
    let finishChat: ((response: Response) => void) | undefined;
    const pendingChat = new Promise<Response>((resolve) => {
      finishChat = resolve;
    });
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/v1/chat') return pendingChat;
      if (url === '/api/v1/chat/capabilities') {
        return Promise.resolve(new Response(JSON.stringify({ models: [] }), { status: 200 }));
      }
      if (url.startsWith('/api/v1/ingest?status=active')) {
        return Promise.resolve(new Response(JSON.stringify({ items: [] }), { status: 200 }));
      }
      return Promise.resolve(new Response('{}', { status: 404 }));
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<ChatWorkspace />, { wrapper });
    const input = screen.getByRole('textbox', { name: 'Prompt' });
    await user.type(input, 'What did I save?{Enter}');

    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith('/api/v1/chat', expect.anything()));
    expect(input).toHaveValue('');
    await act(async () => {
      finishChat?.(
        new Response('event: done\ndata: {"finish_reason":"stop"}\n\n', { status: 200 }),
      );
    });
  });

  it('transitions /upload cleanly from idle to upload_entry, unmounts Hero, keeps single composer, and cancels back to idle without DB call', async () => {
    const user = userEvent.setup();
    const { wrapper } = createWrapper();
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/v1/chat/capabilities') {
        return new Response(
          JSON.stringify({
            default_model_profile: 'everyday',
            default_effort: 'low',
            models: [
              { id: 'everyday', label: 'Nemotron 3.5 Lightning 30B', available: true },
              { id: 'reasoning', label: 'Nemotron 3.5 Super VL 120B', available: true },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.startsWith('/api/v1/ingest?status=active')) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<ChatWorkspace />, { wrapper });

    expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument();
    expect(
      screen.queryByText(
        'Ask across your notes, links, and transcripts — every answer cites its source.',
      ),
    ).not.toBeInTheDocument();

    const input = screen.getByRole('textbox', { name: 'Prompt' });
    await user.type(input, '/upload{Enter}');

    expect(screen.queryByRole('heading', { level: 1 })).not.toBeInTheDocument();
    expect(screen.getByText('Drop files or type notes to save to your memory')).toBeInTheDocument();
    expect(screen.getAllByRole('textbox', { name: 'Prompt' })).toHaveLength(1);
    expect(
      fetchMock.mock.calls.some(([callUrl]) => String(callUrl).includes('/api/v1/conversations')),
    ).toBe(false);

    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument();
  });

  it('hydrates messages and conversation-scoped ingests on /chat/[chatId] and skips redundant fetch when already live', async () => {
    const { wrapper } = createWrapper();
    const validChatId = '11111111111111111111111111111111';
    const convUuid = '11111111-1111-1111-1111-111111111111';

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/v1/chat/capabilities') {
        return new Response(
          JSON.stringify({
            default_model_profile: 'everyday',
            default_effort: 'low',
            models: [],
          }),
          { status: 200 },
        );
      }
      if (url === `/api/v1/conversations/${validChatId}`) {
        return new Response(
          JSON.stringify({
            id: convUuid,
            chat_id: validChatId,
            title: 'Loaded thread',
            timestamp: '2026-12-15T10:00:00Z',
            messages: [
              {
                id: 'm1',
                role: 'user',
                content: 'Hello thread',
                timestamp: '2026-12-15T10:00:00Z',
              },
              {
                id: 'm2',
                role: 'assistant',
                content: 'Loaded assistant reply',
                timestamp: '2026-12-15T10:00:01Z',
              },
            ],
            ingests: [
              {
                ingest_id: 'ing_conv_1',
                status: 'AWAITING_REVIEW',
                review_revision: 1,
                conversation_id: convUuid,
                chat_id: validChatId,
                display_stage: 'Review',
                display_message: 'Review extracted details before saving',
                title: 'Attached Thread Doc',
                summary: 'Thread summary',
                topics: ['routing'],
                entities: [],
                claims: [],
                sources: [
                  { source_id: 'src_1', source_type: 'FILE', original_filename: 'Dockerfile' },
                ],
                warnings: [],
                conflicts: [],
                failure: null,
                created_at: '2026-12-15T10:00:00Z',
                updated_at: '2026-12-15T10:00:00Z',
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const { rerender } = render(<ChatWorkspace routeChatId={validChatId} />, { wrapper });

    await waitFor(() => {
      expect(screen.getByText('Loaded assistant reply')).toBeInTheDocument();
      expect(screen.getByDisplayValue('Attached Thread Doc')).toBeInTheDocument();
    });
    expect(
      fetchMock.mock.calls.filter(([u]) => String(u) === `/api/v1/conversations/${validChatId}`),
    ).toHaveLength(1);

    // Re-rendering while store already holds this conversation skips redundant fetch
    rerender(<ChatWorkspace routeChatId={validChatId} />);
    expect(
      fetchMock.mock.calls.filter(([u]) => String(u) === `/api/v1/conversations/${validChatId}`),
    ).toHaveLength(1);
  });

  it('shows honest unavailable state for invalid or 404 /chat/[chatId]', async () => {
    const { wrapper } = createWrapper();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 })),
    );

    expect(isValidChatIdentifier('not-a-valid-chat-id!')).toBe(false);
    const { unmount } = render(<ChatWorkspace routeChatId="not-a-valid-chat-id!" />, { wrapper });
    expect(await screen.findByText('This conversation is unavailable.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Start a new chat' })).toHaveAttribute('href', '/chat');
    unmount();

    useChatStore.getState().resetChat();
    const missingHexId = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa';
    mockParams = { chatId: missingHexId };
    render(<ChatDetailPage />, { wrapper });
    expect(await screen.findByText('This conversation is unavailable.')).toBeInTheDocument();
  });

  it('persists profile-specific effort preferences in authStore and uiStore', () => {
    useUIStore.getState().hydrateModelPreferences({
      modelProfile: 'everyday',
      effortEveryday: 'low',
      effortReasoning: 'high',
    });
    expect(useUIStore.getState().modelProfile).toBe('everyday');
    expect(useUIStore.getState().effort).toBe('low');

    useUIStore.getState().setModelProfile('reasoning');
    expect(useUIStore.getState().modelProfile).toBe('reasoning');
    expect(useUIStore.getState().effort).toBe('high');
    expect(useUIStore.getState().isThinkModeActive).toBe(true);

    useUIStore.getState().setEffort('medium');
    useUIStore.getState().setModelProfile('everyday');
    expect(useUIStore.getState().effort).toBe('low');
    useUIStore.getState().setModelProfile('reasoning');
    expect(useUIStore.getState().effort).toBe('medium');
  });
});

describe('V1_049 QuickCaptureBar and TriageDashboard integration', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('supports Phase 6 file attachment and rejects unsupported images in QuickCaptureBar', async () => {
    const { wrapper } = createWrapper();
    render(<QuickCaptureBar isOpen onOpenChange={vi.fn()} />, { wrapper });

    const fileInput = screen.getByLabelText('Attach files to Quick Capture') as HTMLInputElement;
    const validFile = new File(['FROM node:20'], 'Dockerfile', { type: '' });
    await act(async () => {
      fireEvent.change(fileInput, { target: { files: [validFile] } });
    });
    expect(screen.getByText('Dockerfile')).toBeInTheDocument();

    const invalidFile = new File(['png'], 'screenshot.png', { type: 'image/png' });
    await act(async () => {
      fireEvent.change(fileInput, { target: { files: [invalidFile] } });
    });
    expect(await screen.findByRole('alert')).toHaveTextContent(/unsupported file/i);
  });

  it('renders public Could not finish stage on failed drafts in TriageDashboard', async () => {
    const { wrapper } = createWrapper();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/ingest')) {
          return new Response(
            JSON.stringify({
              items: [
                {
                  ingest_id: 'ing_triage_fail',
                  status: 'FAILED',
                  review_revision: 1,
                  title: 'Broken Upload',
                  summary: null,
                  topics: [],
                  entities: [],
                  claims: [],
                  sources: [],
                  warnings: [],
                  conflicts: [],
                  failure: {
                    stage: 'EXTRACTING',
                    code: 'TIMEOUT',
                    message: 'Extraction failed.',
                    retryable: true,
                  },
                  created_at: '2026-12-15T00:00:00Z',
                  updated_at: '2026-12-15T00:00:00Z',
                },
              ],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }),
    );

    render(<TriageDashboard />, { wrapper });
    expect(await screen.findByText('Broken Upload')).toBeInTheDocument();
    expect(screen.getByText('Could not finish')).toBeInTheDocument();
    expect(screen.queryByText('FAILED')).not.toBeInTheDocument();
  });
});
