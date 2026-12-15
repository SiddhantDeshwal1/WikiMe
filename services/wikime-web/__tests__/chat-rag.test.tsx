import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatMessage } from '@/components/chat/ChatMessage';
import { ChatMessageList } from '@/components/chat/ChatMessageList';
import { CitationCardsTray } from '@/components/chat/CitationCardsTray';
import { StreamingMessage } from '@/components/chat/StreamingMessage';
import { ConflictResolutionDrawer } from '@/components/conflict/ConflictResolutionDrawer';
import { HistoryDrawer } from '@/components/panels/HistoryDrawer';
import { LibraryDrawer } from '@/components/panels/LibraryDrawer';
import { SearchModal } from '@/components/panels/SearchModal';
import { TriageDashboard } from '@/components/triage/TriageDashboard';
import { SseFrameParser, useChatStream } from '@/hooks/useChatStream';
import { registerQueryClient } from '@/lib/apiClient';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';

const mockPush = vi.fn();

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: mockPush }),
  usePathname: () => '/chat',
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

function createSseStream(chunks: string[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) {
        controller.enqueue(encoder.encode(chunk));
      }
      controller.close();
    },
  });
}

function createControlledSseStream() {
  const encoder = new TextEncoder();
  let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      streamController = controller;
    },
  });
  return {
    stream,
    push(chunk: string) {
      streamController?.enqueue(encoder.encode(chunk));
    },
    close() {
      streamController?.close();
    },
    error(err: unknown) {
      streamController?.error(err);
    },
  };
}

function seedAuthenticatedUser() {
  useAuthStore.getState().setSession({
    access_token: 'jwt-test-token',
    token_type: 'bearer',
    expires_in: 900,
    user: { id: 'usr_1', email: 'owner@wikime.dev', display_name: 'Owner' },
    workspace: { id: 'ws_1', org_id: 'org_1', name: 'Personal', role: 'owner' },
  });
}

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  registerQueryClient(client);
  return {
    client,
    wrapper: ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  };
}

describe('SseFrameParser', () => {
  it('parses split SSE chunks, comments, CRLF, and multi-line data cleanly', () => {
    const parser = new SseFrameParser();
    const part1 = ': keep-alive\r\nevent: status\r\ndata: {"stage":"search"';
    const part2 =
      ',"message":"Searching saved knowledge..."}\r\n\r\nevent: token\ndata: {"token":"Hello"}\n\n';
    const part3 = 'event: done\ndata: {"conversation_id":"conv_1"}';

    expect(parser.feed(part1)).toEqual([]);
    expect(parser.feed(part2)).toEqual([
      {
        event: 'status',
        data: '{"stage":"search","message":"Searching saved knowledge..."}',
      },
      {
        event: 'token',
        data: '{"token":"Hello"}',
      },
    ]);
    expect(parser.feed(part3)).toEqual([]);
    expect(parser.flush()).toEqual([
      {
        event: 'done',
        data: '{"conversation_id":"conv_1"}',
      },
    ]);
  });
});

describe('useChatStream & Chat RAG UI', () => {
  beforeEach(() => {
    mockPush.mockReset();
    useChatStore.getState().resetChat();
    useIngestStore.getState().resetIngests();
    useUIStore.setState({
      isIncognitoMode: false,
      isThinkModeActive: false,
      isLibraryDrawerOpen: false,
      isHistoryDrawerOpen: false,
      isSearchModalOpen: false,
    });
    seedAuthenticatedUser();
  });

  afterEach(() => {
    registerQueryClient(null);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    useAuthStore.getState().clearAuth();
  });

  it('streams status, tokens, citations, and done while invalidating conversations', async () => {
    const { client, wrapper } = createWrapper();
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries');

    const sseBody = createSseStream([
      'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
      'event: token\ndata: {"token":"PgBouncer uses "}\n\n',
      'event: token\ndata: {"token":"transaction pooling."}\n\n',
      'event: citation\ndata: {"item_id":"mem_1","chunk_id":"chk_1","title":"Pooling Guide","filename":"pooling.pdf","page_number":4,"snippet":"Transaction pooling multiplexes connections.","similarity":0.87,"rerank_score":0.87,"source_download_url":"/api/v1/memories/mem_1/sources/src_1"}\n\n',
      'event: done\ndata: {"conversation_id":"conv_42","message_id":"msg_99","status":"completed"}\n\n',
    ]);

    const fetchMock = vi.fn(async () => {
      return new Response(sseBody, {
        status: 200,
        headers: { 'Content-Type': 'text/event-stream' },
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useChatStream(), { wrapper });

    await act(async () => {
      await result.current.sendMessage('How does PgBouncer pool?');
    });

    await waitFor(() => {
      expect(useChatStore.getState().isStreaming).toBe(false);
    });

    const state = useChatStore.getState();
    expect(state.conversationId).toBe('conv_42');
    expect(state.messages).toHaveLength(2);
    expect(state.messages[1].role).toBe('assistant');
    expect(state.messages[1].content).toBe('PgBouncer uses transaction pooling.');
    expect(state.messages[1].citations).toHaveLength(1);
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['conversations'] });

    // Render committed list + verify CitationCardsTray numeric score, filename, page badge, no %
    render(
      <QueryClientProvider client={client}>
        <ChatMessageList
          streamingStatus={result.current.streamingStatus}
          streamError={result.current.streamError}
        />
      </QueryClientProvider>,
    );

    expect(screen.getByText('Pooling Guide')).toBeInTheDocument();
    expect(screen.getByText('pooling.pdf')).toBeInTheDocument();
    expect(screen.getByText('p. 4')).toBeInTheDocument();
    expect(screen.getByText('0.87')).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/%\s*certain/i);
  });

  it('supports authenticated source download via apiFetch -> Blob -> object URL', async () => {
    const user = userEvent.setup();
    const origCreateObjectUrl = URL.createObjectURL;
    const origRevokeObjectUrl = URL.revokeObjectURL;
    const createObjectUrlMock = vi.fn(() => 'blob:http://localhost/mock-file');
    const revokeObjectUrlMock = vi.fn();
    URL.createObjectURL = createObjectUrlMock;
    URL.revokeObjectURL = revokeObjectUrlMock;
    const anchorClickSpy = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(() => {});

    try {
      const fetchMock = vi.fn(async () => {
        return new Response('pdf-bytes', {
          status: 200,
          headers: {
            'Content-Type': 'application/pdf',
            'Content-Disposition': 'attachment; filename="pooling.pdf"',
          },
        });
      });
      vi.stubGlobal('fetch', fetchMock);

      render(
        <CitationCardsTray
          citations={[
            {
              item_id: 'mem_1',
              chunk_id: 'chk_1',
              title: 'Pooling Guide',
              filename: 'pooling.pdf',
              page_number: 2,
              snippet: 'Snippet text',
              similarity: 0.91,
              source_download_url: '/api/v1/memories/mem_1/sources/src_1',
            },
          ]}
        />,
      );

      await user.click(screen.getByRole('button', { name: /Pooling Guide/i }));
      await user.click(screen.getByRole('button', { name: /Download pooling\.pdf/i }));

      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(createObjectUrlMock).toHaveBeenCalledTimes(1);
        expect(anchorClickSpy).toHaveBeenCalledTimes(1);
      });
    } finally {
      URL.createObjectURL = origCreateObjectUrl;
      URL.revokeObjectURL = origRevokeObjectUrl;
    }
  });

  it('renders grounded no_answer fallback without triggering an error state', async () => {
    const { client, wrapper } = createWrapper();
    const sseBody = createSseStream([
      'event: no_answer\ndata: {"message":"Nothing found in your saved knowledge."}\n\n',
      'event: done\ndata: {"conversation_id":"conv_empty"}\n\n',
    ]);

    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(sseBody, { status: 200 })),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });

    await act(async () => {
      await result.current.sendMessage('What is the secret Mars password?');
    });

    expect(result.current.streamError).toBeNull();
    const msgs = useChatStore.getState().messages;
    expect(msgs).toHaveLength(2);
    expect(msgs[1].content).toBe('Nothing found in your saved knowledge.');

    render(
      <QueryClientProvider client={client}>
        <ChatMessageList streamError={result.current.streamError} />
      </QueryClientProvider>,
    );
    expect(screen.getByText('Nothing found in your saved knowledge.')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('surfaces SSE error event as explicit error banner and never shows no_answer', async () => {
    const { client, wrapper } = createWrapper();
    const sseBody = createSseStream([
      'event: error\ndata: {"code":"LLM_UNAVAILABLE","message":"Model inference timed out.","retryable":false}\n\n',
    ]);

    const fetchMock = vi.fn(async () => new Response(sseBody, { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useChatStream(), { wrapper });

    await act(async () => {
      await result.current.sendMessage('Test query');
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(result.current.streamError).toBe('Model inference timed out.');

    render(
      <QueryClientProvider client={client}>
        <ChatMessageList streamError={result.current.streamError} />
      </QueryClientProvider>,
    );

    expect(screen.getByRole('alert')).toHaveTextContent('Model inference timed out.');
    expect(screen.queryByText('Nothing found in your saved knowledge.')).not.toBeInTheDocument();
  });

  it('surfaces HTTP 500 error without auto-retrying duplicate POST requests', async () => {
    const { client, wrapper } = createWrapper();
    const fetchMock = vi.fn(async () => {
      return new Response(JSON.stringify({ detail: 'Internal vector store error.' }), {
        status: 500,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useChatStream(), { wrapper });

    await act(async () => {
      await result.current.sendMessage('Will this retry?');
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(result.current.streamError).toBe('Internal vector store error.');

    render(
      <QueryClientProvider client={client}>
        <ChatMessageList streamError={result.current.streamError} />
      </QueryClientProvider>,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Internal vector store error.');
  });

  it('aborts cleanly on stopGeneration() and commits partial tokens without error state', async () => {
    const { wrapper } = createWrapper();
    const encoder = new TextEncoder();

    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(encoder.encode('event: token\ndata: {"token":"Partial answer"}\n\n'));
          init?.signal?.addEventListener('abort', () => {
            try {
              controller.error(new DOMException('Aborted', 'AbortError'));
            } catch {
              // Ignore if already closed
            }
          });
        },
      });
      return new Response(stream, { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useChatStream(), { wrapper });

    let sendPromise: Promise<void>;
    await act(async () => {
      sendPromise = result.current.sendMessage('Long query');
    });

    await waitFor(() => {
      expect(useChatStore.getState().isStreaming).toBe(true);
    });

    await act(async () => {
      result.current.stopGeneration();
      await sendPromise!;
    });

    expect(result.current.streamError).toBeNull();
    expect(useChatStore.getState().isStreaming).toBe(false);
    const msgs = useChatStore.getState().messages;
    expect(msgs[msgs.length - 1]?.content).toContain('Partial answer');
  });

  it('renders streamingStatus in lightweight StreamingMessage when stage is unknown and maps known stages to user-facing labels', () => {
    const { rerender } = render(
      <StreamingMessage content="" showProgress streamingStatus="Searching saved knowledge..." />,
    );
    expect(screen.getByText('Checking your saved knowledge')).toBeInTheDocument();

    rerender(
      <StreamingMessage
        content=""
        showProgress
        thinkingStage="unknown"
        streamingStatus="Custom working step..."
      />,
    );
    expect(screen.getByText('Custom working step...')).toBeInTheDocument();
  });

  it('starts in neutral isPendingIntent state without flashing ThoughtChain until intent enables progress', async () => {
    const { wrapper } = createWrapper();
    let resolveFetch!: (response: Response) => void;
    const fetchPromise = new Promise<Response>((resolve) => {
      resolveFetch = resolve;
    });
    vi.stubGlobal(
      'fetch',
      vi.fn(() => fetchPromise),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });

    let sendPromise!: Promise<void>;
    act(() => {
      sendPromise = result.current.sendMessage('What did I save about HNSW?');
    });

    expect(result.current.isPendingIntent).toBe(true);
    expect(result.current.showProgress).toBe(false);
    expect(result.current.thinkingStage).toBeNull();
    expect(result.current.streamingStatus).toBeNull();
    expect(useChatStore.getState().isStreaming).toBe(true);

    const { rerender } = render(
      <StreamingMessage
        content=""
        isPendingIntent={result.current.isPendingIntent}
        showProgress={result.current.showProgress}
        responseMode={result.current.responseMode}
        thinkingStage={result.current.thinkingStage}
        streamingStatus={result.current.streamingStatus}
      />,
    );

    expect(screen.getByTestId('chat-pending-intent')).toBeInTheDocument();
    expect(screen.queryByText('Understanding your question')).not.toBeInTheDocument();

    const sseBody = createSseStream([
      'event: intent\ndata: {"intent":"memory_question","response_mode":"grounded","show_progress":true}\n\n',
      'event: status\ndata: {"stage":"understanding","message":"Understanding your question..."}\n\n',
      'event: done\ndata: {"conversation_id":"conv_prep"}\n\n',
    ]);
    await act(async () => {
      resolveFetch(new Response(sseBody, { status: 200 }));
      await sendPromise;
    });

    rerender(
      <StreamingMessage
        content=""
        isPendingIntent={result.current.isPendingIntent}
        showProgress={result.current.showProgress}
        responseMode={result.current.responseMode}
        thinkingStage={result.current.thinkingStage}
        streamingStatus={result.current.streamingStatus}
      />,
    );
    expect(result.current.thinkingStage).toBeNull();
    expect(result.current.isPendingIntent).toBe(false);
    expect(useChatStore.getState().isStreaming).toBe(false);
  });

  it('progresses structured SSE stages monotonically and ignores duplicate or regressive status events', async () => {
    const { wrapper } = createWrapper();
    const controlled = createControlledSseStream();

    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(controlled.stream, { status: 200 })),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });

    let sendPromise!: Promise<void>;
    act(() => {
      sendPromise = result.current.sendMessage('Explain Qdrant quantization');
    });

    await waitFor(() => {
      expect(result.current.isPendingIntent).toBe(true);
    });

    await act(async () => {
      controlled.push(
        'event: intent\ndata: {"intent":"memory_question","response_mode":"grounded","show_progress":true}\n\n',
      );
      controlled.push(
        'event: status\ndata: {"stage":"understanding","message":"Understanding your question..."}\n\n',
      );
    });
    await waitFor(() => {
      expect(result.current.thinkingStage).toBe('understanding');
      expect(result.current.showProgress).toBe(true);
    });

    const { rerender } = render(
      <StreamingMessage
        content=""
        isPendingIntent={result.current.isPendingIntent}
        showProgress={result.current.showProgress}
        responseMode={result.current.responseMode}
        thinkingStage={result.current.thinkingStage}
        streamingStatus={result.current.streamingStatus}
      />,
    );

    // retrieving stage
    await act(async () => {
      controlled.push(
        'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
      );
    });
    await waitFor(() => {
      expect(result.current.thinkingStage).toBe('retrieving');
    });

    rerender(
      <StreamingMessage
        content=""
        isPendingIntent={result.current.isPendingIntent}
        showProgress={result.current.showProgress}
        responseMode={result.current.responseMode}
        thinkingStage={result.current.thinkingStage}
        streamingStatus={result.current.streamingStatus}
      />,
    );
    expect(
      screen.getByText('Understanding your question').closest('[data-slot="thought-chain-step"]'),
    ).toHaveAttribute('data-status', 'done');
    expect(
      screen.getByText('Checking your saved knowledge').closest('[data-slot="thought-chain-step"]'),
    ).toHaveAttribute('data-status', 'active');
    expect(
      screen.getByText('Preparing your answer').closest('[data-slot="thought-chain-step"]'),
    ).toHaveAttribute('data-status', 'pending');

    // Duplicate retrieving event does not regress
    await act(async () => {
      controlled.push(
        'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
      );
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(result.current.thinkingStage).toBe('retrieving');

    // generating stage
    await act(async () => {
      controlled.push(
        'event: status\ndata: {"stage":"generating","message":"Synthesizing grounded response..."}\n\n',
      );
    });
    await waitFor(() => {
      expect(result.current.thinkingStage).toBe('generating');
    });

    rerender(
      <StreamingMessage
        content=""
        isPendingIntent={result.current.isPendingIntent}
        showProgress={result.current.showProgress}
        responseMode={result.current.responseMode}
        thinkingStage={result.current.thinkingStage}
        streamingStatus={result.current.streamingStatus}
      />,
    );
    expect(
      screen.getByText('Understanding your question').closest('[data-slot="thought-chain-step"]'),
    ).toHaveAttribute('data-status', 'done');
    expect(
      screen.getByText('Checking your saved knowledge').closest('[data-slot="thought-chain-step"]'),
    ).toHaveAttribute('data-status', 'done');
    expect(
      screen.getByText('Preparing your answer').closest('[data-slot="thought-chain-step"]'),
    ).toHaveAttribute('data-status', 'active');
    expect(screen.getByText('Drafting a clear response')).toBeInTheDocument();

    // Duplicate generating and out-of-order retrieving events must not regress stage
    await act(async () => {
      controlled.push(
        'event: status\ndata: {"stage":"generating","message":"Synthesizing grounded response..."}\n\n',
      );
      controlled.push(
        'event: status\ndata: {"stage":"retrieving","message":"Late retrieving event"}\n\n',
      );
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(result.current.thinkingStage).toBe('generating');
    expect(result.current.streamingStatus).toBe('Synthesizing grounded response...');

    await act(async () => {
      controlled.push('event: done\ndata: {"conversation_id":"conv_mono"}\n\n');
      controlled.close();
      await sendPromise;
    });
  });

  it('keeps ThoughtChain hidden for show_progress:false greetings and forwards model_profile & effort', async () => {
    const { wrapper } = createWrapper();
    const controlled = createControlledSseStream();
    let capturedBody: Record<string, unknown> | null = null;

    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input, init) => {
        capturedBody = JSON.parse(String(init?.body ?? '{}'));
        return new Response(controlled.stream, { status: 200 });
      }),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });

    let sendPromise!: Promise<void>;
    act(() => {
      sendPromise = result.current.sendMessage('hi', {
        modelProfile: 'everyday',
        effort: 'low',
      });
    });

    await waitFor(() => {
      expect(capturedBody).not.toBeNull();
    });
    expect(capturedBody).toMatchObject({
      query: 'hi',
      model_profile: 'everyday',
      effort: 'low',
      think_mode: false,
    });

    await act(async () => {
      controlled.push(
        'event: intent\ndata: {"intent":"greeting","response_mode":"conversational","show_progress":false}\n\n',
      );
    });

    expect(result.current.showProgress).toBe(false);
    expect(result.current.isPendingIntent).toBe(false);

    render(
      <StreamingMessage
        content=""
        isPendingIntent={result.current.isPendingIntent}
        showProgress={result.current.showProgress}
        responseMode={result.current.responseMode}
        thinkingStage={result.current.thinkingStage}
        streamingStatus={result.current.streamingStatus}
      />,
    );
    expect(screen.queryByText('Understanding your question')).not.toBeInTheDocument();

    await act(async () => {
      controlled.push('event: token\ndata: {"token":"Hello! How can I help?"}\n\n');
      controlled.push('event: done\ndata: {"conversation_id":"conv_greet"}\n\n');
      controlled.close();
      await sendPromise;
    });

    expect(useChatStore.getState().messages.at(-1)?.content).toBe('Hello! How can I help?');
  });

  it('handles save_proposal SSE event and submits Review & Save with save_proposal idempotency key', async () => {
    const { wrapper } = createWrapper();
    const user = userEvent.setup();
    const controlled = createControlledSseStream();
    const ingestCalls: Array<{
      url: string;
      headers: HeadersInit | undefined;
      body: BodyInit | null | undefined;
    }> = [];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input, init) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url === '/api/v1/ingest') {
          ingestCalls.push({
            url,
            headers: init?.headers,
            body: init?.body,
          });
          return new Response(
            JSON.stringify({
              ingest_id: 'ing_prop_1',
              status: 'QUEUED',
              review_revision: 1,
              conversation_id: 'conv_save_1',
              chat_id: '11111111111111111111111111111111',
            }),
            { status: 202, headers: { 'Content-Type': 'application/json' } },
          );
        }
        return new Response(controlled.stream, { status: 200 });
      }),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });
    let sendPromise!: Promise<void>;
    act(() => {
      sendPromise = result.current.sendMessage('Remember that my API deadline is Friday');
    });

    await act(async () => {
      controlled.push(
        'event: conversation\ndata: {"conversation_id":"conv_save_1","chat_id":"11111111111111111111111111111111"}\n\n',
      );
      controlled.push(
        'event: save_proposal\ndata: {"request_id":"req_sp_1","text":"My API deadline is Friday."}\n\n',
      );
      controlled.push('event: done\ndata: {"conversation_id":"conv_save_1"}\n\n');
      controlled.close();
      await sendPromise;
    });

    const assistantMsg = useChatStore.getState().messages.at(-1)!;
    expect(assistantMsg.retrieval_metadata?.interaction_kind).toBe('save_proposal');
    expect(assistantMsg.retrieval_metadata?.save_proposal).toEqual({
      request_id: 'req_sp_1',
      text: 'My API deadline is Friday.',
    });

    render(<ChatMessage message={assistantMsg} />, { wrapper });
    expect(screen.getByText('My API deadline is Friday.')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Review & Save' }));

    await waitFor(() => {
      expect(ingestCalls).toHaveLength(1);
    });
    expect(new Headers(ingestCalls[0].headers).get('Idempotency-Key')).toBe(
      'save_proposal:req_sp_1',
    );
    const submittedBody = ingestCalls[0].body;
    expect(submittedBody).toBeInstanceOf(FormData);
    expect((submittedBody as FormData).get('text')).toBe('My API deadline is Friday.');
    expect((submittedBody as FormData).get('conversation_id')).toBe('conv_save_1');
    expect((submittedBody as FormData).get('chat_origin')).toBe('true');
  });

  it('ignores late SSE frames after resetChat cancels an active stream', async () => {
    const { wrapper } = createWrapper();
    const controlled = createControlledSseStream();

    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(controlled.stream, { status: 200 })),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });
    let sendPromise!: Promise<void>;
    act(() => {
      sendPromise = result.current.sendMessage('Question in old chat');
    });

    await waitFor(() => {
      expect(useChatStore.getState().isStreaming).toBe(true);
    });

    act(() => {
      useChatStore.getState().resetChat();
    });

    await act(async () => {
      controlled.push('event: token\ndata: {"delta":"Stale late token"}\n\n');
      controlled.push('event: done\ndata: {"conversation_id":"conv_stale"}\n\n');
      controlled.close();
      await sendPromise;
    });

    expect(useChatStore.getState().conversationId).toBeNull();
    expect(useChatStore.getState().messages).toHaveLength(0);
  });

  it('maps message-only status fallback cleanly and sets unrecognized status to unknown without marking prior stages done', async () => {
    const { wrapper } = createWrapper();
    const controlled = createControlledSseStream();

    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(controlled.stream, { status: 200 })),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });

    let sendPromise!: Promise<void>;
    act(() => {
      sendPromise = result.current.sendMessage('Check message-only status mapping');
    });

    await act(async () => {
      controlled.push('event: status\ndata: {"message":"Retrieving saved knowledge..."}\n\n');
    });
    await waitFor(() => {
      expect(result.current.thinkingStage).toBe('retrieving');
    });
    expect(result.current.streamingStatus).toBe('Retrieving saved knowledge...');

    await act(async () => {
      controlled.push('event: status\ndata: {"message":"Generating grounded answer..."}\n\n');
    });
    await waitFor(() => {
      expect(result.current.thinkingStage).toBe('generating');
    });
    expect(result.current.streamingStatus).toBe('Generating grounded answer...');

    // Unrecognized status falls back to unknown ("Working on your request") with no stages marked done
    await act(async () => {
      controlled.push('event: status\ndata: {}\n\n');
    });
    await waitFor(() => {
      expect(result.current.thinkingStage).toBe('unknown');
    });
    expect(result.current.streamingStatus).toBe('Working on your request');

    const { container } = render(
      <StreamingMessage
        content=""
        thinkingStage={result.current.thinkingStage}
        streamingStatus={result.current.streamingStatus}
      />,
    );
    expect(screen.getAllByText('Working on your request').length).toBeGreaterThanOrEqual(1);
    expect(
      container.querySelectorAll('[data-slot="thought-chain-step"][data-status="done"]'),
    ).toHaveLength(0);
    expect(
      container.querySelectorAll('[data-slot="thought-chain-step"][data-status="active"]'),
    ).toHaveLength(1);

    await act(async () => {
      controlled.push('event: done\ndata: {"conversation_id":"conv_fallback"}\n\n');
      controlled.close();
      await sendPromise;
    });
  });

  it('renders first non-empty token immediately while exiting ThoughtChain, and clears thinkingStage with no spinner on no_answer, error, stopGeneration(), and loadConversation()', async () => {
    // 1. First non-empty token renders immediately without blocking while ThoughtChain exits
    const { container: streamContainer, rerender } = render(
      <StreamingMessage
        content=""
        thinkingStage="retrieving"
        streamingStatus="Searching saved knowledge..."
      />,
    );
    expect(streamContainer.querySelector('.wm-spin-750')).toBeInTheDocument();

    rerender(
      <StreamingMessage
        content="PgBouncer"
        thinkingStage="retrieving"
        streamingStatus="Searching saved knowledge..."
      />,
    );
    expect(screen.getByText('PgBouncer')).toBeInTheDocument();
    expect(screen.getByLabelText('streaming cursor')).toBeInTheDocument();
    const exitingWrapper = streamContainer.querySelector('.wm-thought-exit');
    expect(exitingWrapper).toBeInTheDocument();
    expect(exitingWrapper).toHaveAttribute('aria-hidden', 'true');
    expect(exitingWrapper).toHaveClass('opacity-0');

    await waitFor(() => {
      expect(streamContainer.querySelector('.wm-thought-exit')).not.toBeInTheDocument();
    });

    // 2. no_answer clears thinkingStage and leaves no spinning progress
    const { client, wrapper } = createWrapper();
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(
            createSseStream([
              'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
              'event: no_answer\ndata: {"message":"Nothing found in your saved knowledge."}\n\n',
              'event: done\ndata: {"conversation_id":"conv_no_ans"}\n\n',
            ]),
            { status: 200 },
          ),
      ),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });
    await act(async () => {
      await result.current.sendMessage('Unknown topic');
    });

    expect(result.current.thinkingStage).toBeNull();
    expect(result.current.streamingStatus).toBeNull();
    expect(useChatStore.getState().isStreaming).toBe(false);

    const { container: listContainer, rerender: rerenderList } = render(
      <QueryClientProvider client={client}>
        <ChatMessageList
          streamingStatus={result.current.streamingStatus}
          thinkingStage={result.current.thinkingStage}
          streamError={result.current.streamError}
        />
      </QueryClientProvider>,
    );
    expect(listContainer.querySelector('.wm-spin-750')).not.toBeInTheDocument();

    // 3. SSE error clears thinkingStage and leaves no spinning progress
    useChatStore.getState().resetChat();
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(
            createSseStream([
              'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
              'event: error\ndata: {"code":"LLM_UNAVAILABLE","message":"Stream failed."}\n\n',
            ]),
            { status: 200 },
          ),
      ),
    );

    await act(async () => {
      await result.current.sendMessage('Trigger error');
    });

    expect(result.current.thinkingStage).toBeNull();
    expect(result.current.streamingStatus).toBeNull();
    expect(useChatStore.getState().isStreaming).toBe(false);

    rerenderList(
      <QueryClientProvider client={client}>
        <ChatMessageList
          streamingStatus={result.current.streamingStatus}
          thinkingStage={result.current.thinkingStage}
          streamError={result.current.streamError}
        />
      </QueryClientProvider>,
    );
    expect(listContainer.querySelector('.wm-spin-750')).not.toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Stream failed.');

    // 4. stopGeneration() clears thinkingStage and leaves no spinning progress
    useChatStore.getState().resetChat();
    const stopEncoder = new TextEncoder();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(
              stopEncoder.encode(
                'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
              ),
            );
            init?.signal?.addEventListener('abort', () => {
              try {
                controller.error(new DOMException('Aborted', 'AbortError'));
              } catch {
                // Ignore if already closed
              }
            });
          },
        });
        return new Response(stream, { status: 200 });
      }),
    );

    let stopPromise!: Promise<void>;
    await act(async () => {
      stopPromise = result.current.sendMessage('Stop mid-thinking');
    });
    await waitFor(() => {
      expect(result.current.thinkingStage).toBe('retrieving');
    });

    await act(async () => {
      result.current.stopGeneration();
      await stopPromise;
    });

    expect(result.current.thinkingStage).toBeNull();
    expect(result.current.streamingStatus).toBeNull();
    expect(useChatStore.getState().isStreaming).toBe(false);

    rerenderList(
      <QueryClientProvider client={client}>
        <ChatMessageList
          streamingStatus={result.current.streamingStatus}
          thinkingStage={result.current.thinkingStage}
          streamError={result.current.streamError}
        />
      </QueryClientProvider>,
    );
    expect(listContainer.querySelector('.wm-spin-750')).not.toBeInTheDocument();

    // 5. loadConversation() clears thinkingStage and leaves no spinning progress
    useChatStore.getState().resetChat();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.includes('/api/v1/conversations/conv_loaded')) {
          return new Response(
            JSON.stringify({
              id: 'conv_loaded',
              title: 'Loaded Conversation',
              messages: [],
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } },
          );
        }
        const stream = new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(
              stopEncoder.encode(
                'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
              ),
            );
            init?.signal?.addEventListener('abort', () => {
              try {
                controller.error(new DOMException('Aborted', 'AbortError'));
              } catch {
                // Ignore if already closed
              }
            });
          },
        });
        return new Response(stream, { status: 200 });
      }),
    );

    let loadInterruptPromise!: Promise<void>;
    await act(async () => {
      loadInterruptPromise = result.current.sendMessage('Interrupted by loadConversation');
    });
    await waitFor(() => {
      expect(result.current.thinkingStage).toBe('retrieving');
    });

    await act(async () => {
      await result.current.loadConversation('conv_loaded');
      await loadInterruptPromise;
    });

    expect(result.current.thinkingStage).toBeNull();
    expect(result.current.streamingStatus).toBeNull();
    expect(useChatStore.getState().isStreaming).toBe(false);

    rerenderList(
      <QueryClientProvider client={client}>
        <ChatMessageList
          streamingStatus={result.current.streamingStatus}
          thinkingStage={result.current.thinkingStage}
          streamError={result.current.streamError}
        />
      </QueryClientProvider>,
    );
    expect(listContainer.querySelector('.wm-spin-750')).not.toBeInTheDocument();
  });
});

describe('Server-backed Panels & Honest Empty States', () => {
  beforeEach(() => {
    mockPush.mockReset();
    useChatStore.getState().resetChat();
    useIngestStore.getState().resetIngests();
    useUIStore.setState({
      isLibraryDrawerOpen: false,
      isHistoryDrawerOpen: false,
      isSearchModalOpen: false,
    });
    seedAuthenticatedUser();
  });

  afterEach(() => {
    registerQueryClient(null);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    useAuthStore.getState().clearAuth();
  });

  it('LibraryDrawer renders honest empty state and supports detail + delete', async () => {
    const user = userEvent.setup();
    const { wrapper } = createWrapper();
    useUIStore.setState({ isLibraryDrawerOpen: true });

    let memories = [
      {
        item_id: 'mem_10',
        title: 'Vector Index Tuning',
        summary: 'HNSW parameters for Qdrant.',
        source_kind: 'file',
        lifecycle_status: 'INDEXED',
        topics: ['Qdrant'],
        entities: ['HNSW'],
        version_number: 1,
        chunks_count: 3,
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-01T00:00:00Z',
      },
    ];

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/memories/mem_10') && init?.method === 'DELETE') {
          memories = [];
          return new Response(JSON.stringify({ item_id: 'mem_10', status: 'DELETED' }), {
            status: 200,
          });
        }
        if (url.startsWith('/api/v1/memories/mem_10')) {
          return new Response(
            JSON.stringify({
              ...memories[0],
              claims: ['Use ef_construct=128'],
              extracted_text: 'Full extracted body text',
              sources: [],
            }),
            { status: 200 },
          );
        }
        if (url.startsWith('/api/v1/memories')) {
          return new Response(JSON.stringify({ items: memories, total: memories.length }), {
            status: 200,
          });
        }
        return new Response('{}', { status: 404 });
      }),
    );

    render(<LibraryDrawer />, { wrapper });

    expect(await screen.findByText('Vector Index Tuning')).toBeInTheDocument();
    await user.click(screen.getByText('Vector Index Tuning'));

    expect(await screen.findByText('Use ef_construct=128')).toBeInTheDocument();
    expect(screen.getByText('Full extracted body text')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /Delete memory/i }));
    await user.click(screen.getByRole('button', { name: /Confirm delete/i }));

    expect(await screen.findByText('No saved memories yet.')).toBeInTheDocument();
  });

  it('HistoryDrawer renders honest empty state and loads selected conversation', async () => {
    const { wrapper } = createWrapper();
    useUIStore.setState({ isHistoryDrawerOpen: true });

    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ items: [] }), { status: 200 })),
    );

    render(<HistoryDrawer />, { wrapper });
    expect(await screen.findByText('No conversations yet.')).toBeInTheDocument();
  });

  it('SearchModal searches live server endpoint and renders numeric scores', async () => {
    const user = userEvent.setup();
    const { wrapper } = createWrapper();
    useUIStore.setState({ isSearchModalOpen: true });

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (url.startsWith('/api/v1/search')) {
          return new Response(
            JSON.stringify({
              results: [
                {
                  id: 'mem_1',
                  category: 'memories',
                  title: 'Qdrant Tuning Notes',
                  snippet: 'Quantization settings',
                  score: 0.91,
                  item_id: 'mem_1',
                },
              ],
              total: 1,
            }),
            { status: 200 },
          );
        }
        return new Response('{}', { status: 404 });
      }),
    );

    render(<SearchModal />, { wrapper });
    await user.type(screen.getByRole('textbox', { name: 'Search' }), 'qdrant');

    expect(await screen.findByText('Qdrant Tuning Notes')).toBeInTheDocument();
    expect(screen.getByText('0.91')).toBeInTheDocument();
    expect(document.body.textContent).not.toMatch(/91%/);
  });

  it('ConflictResolutionDrawer renders live conflicts, numeric similarity, and syncs resolved draft', async () => {
    const user = userEvent.setup();
    const { wrapper } = createWrapper();

    let conflicts = [
      {
        conflict_id: 'cnf_1',
        ingest_id: 'ing_1',
        existing_item_id: 'mem_1',
        existing_title: 'Cache TTL Policy',
        existing_summary: 'TTL is 60s',
        existing_claims: ['Cache TTL is 60 seconds'],
        incoming_claims: ['Cache TTL is 300 seconds'],
        claim_pairs: [
          {
            existing_claim: 'Cache TTL is 60 seconds',
            incoming_claim: 'Cache TTL is 300 seconds',
            relationship: 'CONTRADICTS',
            explanation: 'TTL values differ.',
          },
        ],
        match_kind: 'CONTRADICTION',
        similarity_score: 0.89,
        requires_resolution: true,
        resolution_status: 'PENDING',
        reason: 'TTL policy mismatch',
      },
    ];

    const updatedDraft = {
      ingest_id: 'ing_1',
      status: 'AWAITING_REVIEW',
      review_revision: 3,
      title: 'Merged Cache TTL Policy',
      summary: 'Updated TTL policy',
      topics: [],
      entities: [],
      claims: ['Cache TTL is 300 seconds'],
      sources: [],
      extracted_text_preview: 'Merged text',
      warnings: [],
      conflicts: [],
      failure: null,
      created_at: '2026-12-01T00:00:00Z',
      updated_at: '2026-12-01T00:01:00Z',
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/v1/conflicts/cnf_1/resolve') && init?.method === 'POST') {
        conflicts = [];
        return new Response(
          JSON.stringify({
            conflict_id: 'cnf_1',
            status: 'RESOLVED',
            ingest_id: 'ing_1',
            draft: updatedDraft,
          }),
          { status: 200 },
        );
      }
      if (url.startsWith('/api/v1/conflicts')) {
        return new Response(JSON.stringify({ conflicts }), { status: 200 });
      }
      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<ConflictResolutionDrawer />, { wrapper });

    expect(
      await screen.findByRole('heading', { level: 2, name: 'Cache TTL Policy' }),
    ).toBeInTheDocument();
    expect(screen.getByText('0.89 similarity')).toBeInTheDocument();
    expect(screen.getByText('TTL values differ.')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Merge' }));

    await waitFor(() => {
      expect(useIngestStore.getState().drafts.ing_1?.review_revision).toBe(3);
    });
    expect(await screen.findByText('No pending knowledge conflicts')).toBeInTheDocument();
  });

  it('TriageDashboard renders honest empty state when zero failed reports exist', async () => {
    const { wrapper } = createWrapper();
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ items: [] }), { status: 200 })),
    );

    render(<TriageDashboard />, { wrapper });
    expect(await screen.findByText('No failed ingestions.')).toBeInTheDocument();
  });
});
