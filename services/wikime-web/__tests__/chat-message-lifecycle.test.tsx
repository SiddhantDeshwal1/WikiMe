import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatComposer } from '@/components/chat/ChatComposer';
import { ChatMessage } from '@/components/chat/ChatMessage';
import { ChatMessageList } from '@/components/chat/ChatMessageList';
import { ChatWorkspace } from '@/components/chat/ChatWorkspace';
import { StreamingMessage } from '@/components/chat/StreamingMessage';
import { Sidebar } from '@/components/layout/Sidebar';
import { EMPTY_STREAM_ERROR_MESSAGE, useChatStream } from '@/hooks/useChatStream';
import { AUTH_EXPIRED_MESSAGE, apiFetch, registerQueryClient } from '@/lib/apiClient';
import {
  abortActiveStream,
  cancelPendingConversationSwitch,
  switchToConversation,
} from '@/lib/chatStreamManager';
import type { ChatMessageDTO } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';

const mockPush = vi.fn();
const mockReplace = vi.fn();
let mockPathname = '/chat';
let mockParams: Record<string, string> = {};

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    push: mockPush,
    replace: mockReplace,
    prefetch: vi.fn(),
  }),
  usePathname: () => mockPathname,
  useParams: () => mockParams,
}));

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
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

function createControlledStream() {
  const encoder = new TextEncoder();
  let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  const stream = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
  });
  return {
    stream,
    push(chunk: string) {
      controller?.enqueue(encoder.encode(chunk));
    },
    close() {
      controller?.close();
    },
    error(err: unknown) {
      controller?.error(err);
    },
  };
}

function seedAuth() {
  useAuthStore.getState().setSession({
    access_token: 'jwt-lifecycle-token',
    token_type: 'bearer',
    expires_in: 900,
    user: { id: 'usr_lc', email: 'lc@wikime.dev', display_name: 'Lifecycle User' },
    workspace: { id: 'ws_lc', org_id: 'org_lc', name: 'Personal', role: 'owner' },
  });
}

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  registerQueryClient(client);
  return {
    client,
    wrapper: ({ children }: { children: React.ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  };
}

describe('V1_053 Chat Message Lifecycle & Disappearing-Message Fixes', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockPathname = '/chat';
    mockParams = {};
    abortActiveStream();
    cancelPendingConversationSwitch();
    useChatStore.getState().resetChat();
    useIngestStore.getState().resetIngests();
    useUIStore.setState({
      isIncognitoMode: false,
      isThinkModeActive: false,
      isSidebarExpanded: true,
      isHistoryDrawerOpen: false,
      isLibraryDrawerOpen: false,
      isSearchModalOpen: false,
      modelProfile: 'everyday',
      effort: 'low',
      effortByProfile: { everyday: 'low', reasoning: 'high' },
    });
    seedAuth();
    window.history.replaceState(null, '', '/chat');
  });

  afterEach(() => {
    abortActiveStream();
    cancelPendingConversationSwitch();
    registerQueryClient(null);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    useAuthStore.getState().clearAuth();
  });

  it('Trigger 1: releases stream lock immediately on terminal done SSE before HTTP EOF so Turn 2 succeeds', async () => {
    const { wrapper } = createWrapper();
    const turn1 = createControlledStream();
    const turn2 = createControlledStream();
    let callCount = 0;

    const fetchMock = vi.fn(async () => {
      callCount += 1;
      if (callCount === 1) {
        return new Response(turn1.stream, { status: 200 });
      }
      return new Response(turn2.stream, { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useChatStream(), { wrapper });

    let p1!: Promise<void>;
    await act(async () => {
      p1 = result.current.sendMessage('Turn 1 question');
      turn1.push(
        'event: token\ndata: {"token":"Turn 1 answer"}\n\nevent: done\ndata: {"conversation_id":"conv_t1"}\n\n',
      );
      // Intentionally do NOT close turn1 (pre-EOF hang)!
      await p1;
    });

    expect(useChatStore.getState().isStreaming).toBe(false);
    expect(useChatStore.getState().messages).toHaveLength(2);
    expect(useChatStore.getState().messages[1].content).toBe('Turn 1 answer');

    // Immediately fire Turn 2 while Turn 1 HTTP stream is still unclosed!
    await act(async () => {
      const p2 = result.current.sendMessage('Turn 2 question');
      turn2.push(
        'event: token\ndata: {"token":"Turn 2 answer"}\n\nevent: done\ndata: {"conversation_id":"conv_t1"}\n\n',
      );
      turn2.close();
      await p2;
    });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const msgs = useChatStore.getState().messages;
    expect(msgs.map((m) => m.content)).toEqual([
      'Turn 1 question',
      'Turn 1 answer',
      'Turn 2 question',
      'Turn 2 answer',
    ]);

    // Closing turn1 late must never corrupt Turn 2 state
    turn1.close();
  });

  it('Trigger 2: cancels active stream before switching conversations in Sidebar and ignores superseded switch', async () => {
    const { wrapper } = createWrapper();
    const activeStream = createControlledStream();
    let abortedConv2 = false;
    let resolveConv2!: (res: Response) => void;
    const conv2Promise = new Promise<Response>((resolve) => {
      resolveConv2 = resolve;
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url === '/api/v1/chat') {
        return new Response(activeStream.stream, { status: 200 });
      }
      if (url === '/api/v1/conversations/conv_2') {
        init?.signal?.addEventListener('abort', () => {
          abortedConv2 = true;
        });
        return conv2Promise;
      }
      if (url === '/api/v1/conversations/conv_3') {
        return new Response(
          JSON.stringify({
            id: 'conv_3',
            chat_id: '33333333333333333333333333333333',
            title: 'Conv Three',
            timestamp: '2026-12-24T00:00:00Z',
            messages: [
              {
                id: 'c3_m1',
                role: 'user',
                content: 'Latest chat',
                timestamp: '2026-12-24T00:00:00Z',
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (url.startsWith('/api/v1/conversations')) {
        return new Response(
          JSON.stringify({
            items: [
              { id: 'conv_2', title: 'Conv Two', timestamp: '2026-12-24T00:00:00Z' },
              { id: 'conv_3', title: 'Conv Three', timestamp: '2026-12-24T00:00:00Z' },
            ],
          }),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify({ items: [], conflicts: [] }), { status: 200 });
    });
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useChatStream(), { wrapper });
    act(() => {
      void result.current.sendMessage('Streaming in old chat');
    });
    await waitFor(() => expect(useChatStore.getState().isStreaming).toBe(true));

    const user = userEvent.setup();
    render(<Sidebar />, { wrapper });
    await screen.findByText('Conv Two');

    // Click Conv Two (slow), then immediately click Conv Three (fast)
    await user.click(screen.getByRole('button', { name: 'Conv Two' }));
    expect(useChatStore.getState().isStreaming).toBe(false);

    await user.click(screen.getByRole('button', { name: 'Conv Three' }));
    await waitFor(() => {
      expect(useChatStore.getState().conversationId).toBe('conv_3');
      expect(useChatStore.getState().messages[0]?.content).toBe('Latest chat');
    });
    expect(abortedConv2).toBe(true);

    // Late resolution for Conv Two must NOT overwrite Conv Three
    await act(async () => {
      resolveConv2(
        new Response(
          JSON.stringify({
            id: 'conv_2',
            title: 'Conv Two',
            timestamp: '2026-12-24T00:00:00Z',
            messages: [
              {
                id: 'c2_m1',
                role: 'user',
                content: 'Stale conv 2',
                timestamp: '2026-12-24T00:00:00Z',
              },
            ],
          }),
          { status: 200 },
        ),
      );
      await Promise.resolve();
    });

    expect(useChatStore.getState().conversationId).toBe('conv_3');
    expect(useChatStore.getState().messages[0]?.content).toBe('Latest chat');
  });

  it('Trigger 3: mergeHydratedMessages preserves pending/failed local turns during slow hydration', async () => {
    const store = useChatStore.getState();
    store.beginOptimisticTurn('req_pending', 'Pending local message');
    store.markTurnAccepted('req_pending');
    store.beginOptimisticTurn('req_failed', 'Failed local message');
    store.markTurnAccepted('req_failed');
    store.failAcceptedTurn('req_failed', 'Upstream timeout', true);

    const serverMessages: ChatMessageDTO[] = [
      {
        id: 'srv_1',
        role: 'user',
        content: 'Earlier saved turn',
        timestamp: '2026-12-24T00:00:00Z',
      },
      {
        id: 'srv_2',
        role: 'assistant',
        content: 'Earlier answer',
        timestamp: '2026-12-24T00:00:01Z',
      },
    ];

    store.mergeHydratedMessages(serverMessages);

    const merged = useChatStore.getState().messages;
    expect(merged.map((m) => m.content)).toEqual([
      'Earlier saved turn',
      'Earlier answer',
      'Pending local message',
      'Failed local message',
    ]);
    expect(merged[3].delivery_state).toBe('failed');
    expect(merged[3].error_message).toBe('Upstream timeout');
    expect(merged[3].retryable).toBe(true);

    // Also verifies switchToConversation hydrate mode preserves local turns
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              id: 'conv_h',
              chat_id: 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
              title: 'Hydrate test',
              timestamp: '2026-12-24T00:00:00Z',
              messages: serverMessages,
            }),
            { status: 200 },
          ),
      ),
    );
    await switchToConversation('conv_h', { mode: 'hydrate' });
    expect(useChatStore.getState().messages.map((m) => m.content)).toContain(
      'Failed local message',
    );
  });

  it('Trigger 4: preserves unaccepted draft and shows explicit auth-expired feedback on 401 refresh failure', async () => {
    useChatStore.getState().beginOptimisticTurn('req_401', 'Preserve my important question');

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'Unauthorized' }), { status: 401 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ detail: 'Refresh expired' }), { status: 401 }),
      );
    vi.stubGlobal('fetch', fetchMock);

    const res = await apiFetch('/api/v1/chat', { method: 'POST' });
    expect(res.status).toBe(401);

    const state = useChatStore.getState();
    expect(state.restoredDraft).toBe('Preserve my important question');
    expect(state.authExpiredMessage).toBe(AUTH_EXPIRED_MESSAGE);

    render(<ChatComposer onSubmit={vi.fn()} />);
    await waitFor(() => {
      expect(screen.getByRole('textbox', { name: 'Prompt' })).toHaveValue(
        'Preserve my important question',
      );
    });

    render(<ChatMessageList />);
    expect(screen.getByTestId('auth-expired-banner')).toHaveTextContent(AUTH_EXPIRED_MESSAGE);
  });

  it('Trigger 5: syncs Turn-1 URL via router.replace instead of window.history.replaceState', async () => {
    const { wrapper } = createWrapper();
    const replaceStateSpy = vi.spyOn(window.history, 'replaceState');
    const chatId = 'abcdef0123456789abcdef0123456789';

    const stream = new ReadableStream<Uint8Array>({
      start(c) {
        const enc = new TextEncoder();
        c.enqueue(
          enc.encode(
            `event: conversation\ndata: {"conversation_id":"conv_new","chat_id":"${chatId}"}\n\n`,
          ),
        );
        c.enqueue(enc.encode('event: token\ndata: {"token":"Hi"}\n\n'));
        c.enqueue(enc.encode('event: done\ndata: {"conversation_id":"conv_new"}\n\n'));
        c.close();
      },
    });
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(stream, { status: 200 })),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });
    await act(async () => {
      await result.current.sendMessage('First turn');
    });

    expect(mockReplace).toHaveBeenCalledWith(`/chat/${chatId}`, { scroll: false });
    expect(replaceStateSpy).not.toHaveBeenCalled();
  });

  it('Trigger 6: empty 200 OK EOF keeps user message visible with retryable error and working Retry button', async () => {
    const { wrapper } = createWrapper();
    const user = userEvent.setup();
    let callNum = 0;

    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        callNum += 1;
        if (callNum === 1) {
          // Empty 200 OK stream with immediate EOF
          return new Response('', {
            status: 200,
            headers: { 'Content-Type': 'text/event-stream' },
          });
        }
        return new Response(
          'event: token\ndata: {"token":"Recovered reply"}\n\nevent: done\ndata: {"conversation_id":"conv_r"}\n\n',
          { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
        );
      }),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });
    await act(async () => {
      await result.current.sendMessage('Retryable question');
    });

    const failedMsgs = useChatStore.getState().messages;
    expect(failedMsgs).toHaveLength(1);
    expect(failedMsgs[0].content).toBe('Retryable question');
    expect(failedMsgs[0].delivery_state).toBe('failed');
    expect(failedMsgs[0].retryable).toBe(true);
    expect(failedMsgs[0].error_message).toBe(EMPTY_STREAM_ERROR_MESSAGE);

    render(
      <ChatMessageList
        streamError={result.current.streamError}
        onRetryMessage={(msg) =>
          void result.current.sendMessage(msg.content, {
            retryClientRequestId: msg.client_request_id ?? msg.id,
          })
        }
      />,
      { wrapper },
    );

    expect(screen.getByTestId('user-turn-error')).toHaveTextContent(EMPTY_STREAM_ERROR_MESSAGE);
    await user.click(screen.getByRole('button', { name: /retry/i }));

    await waitFor(() => {
      const msgs = useChatStore.getState().messages;
      expect(msgs).toHaveLength(2);
      expect(msgs[0].delivery_state).toBe('completed');
      expect(msgs[1].content).toBe('Recovered reply');
    });
  });

  it('restores draft automatically in ChatComposer when an unaccepted HTTP 500 submit fails', async () => {
    const { wrapper } = createWrapper();
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: 'Server busy' }), {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          }),
      ),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });
    render(
      <ChatComposer
        onSubmit={(payload) => {
          void result.current.sendMessage(payload.text);
          return true;
        }}
      />,
      { wrapper },
    );

    const input = screen.getByRole('textbox', { name: 'Prompt' });
    fireEvent.change(input, { target: { value: 'Draft to recover' } });
    fireEvent.keyDown(input, { key: 'Enter', code: 'Enter' });

    await waitFor(() => {
      expect(useChatStore.getState().messages).toHaveLength(0);
      expect(input).toHaveValue('Draft to recover');
    });
  });

  it('StrictMode double-effect on /chat/[chatId] completes without stalling isLoadingRouteChat', async () => {
    const { wrapper } = createWrapper();
    const validChatId = '44444444444444444444444444444444';

    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url === `/api/v1/conversations/${validChatId}`) {
          return new Response(
            JSON.stringify({
              id: '44444444-4444-4444-4444-444444444444',
              chat_id: validChatId,
              title: 'StrictMode Thread',
              timestamp: '2026-12-24T00:00:00Z',
              messages: [
                {
                  id: 'sm_1',
                  role: 'assistant',
                  content: 'Loaded cleanly under StrictMode',
                  timestamp: '2026-12-24T00:00:00Z',
                },
              ],
            }),
            { status: 200 },
          );
        }
        return new Response(JSON.stringify({ models: [], items: [] }), { status: 200 });
      }),
    );

    render(
      <React.StrictMode>
        <ChatWorkspace routeChatId={validChatId} />
      </React.StrictMode>,
      { wrapper },
    );

    await waitFor(() => {
      expect(useChatStore.getState().conversationId).toBe('44444444-4444-4444-4444-444444444444');
      expect(screen.queryByText('Loading conversation…')).toBeNull();
      expect(screen.getByText('Loaded cleanly under StrictMode')).toBeInTheDocument();
    });
  });

  it('opens focused capture view on bare /upload in active chats and returns to messages on Cancel', async () => {
    const user = userEvent.setup();
    const { wrapper } = createWrapper();

    useChatStore.getState().setConversationId('conv_active', '55555555555555555555555555555555');
    useChatStore.getState().setMessages([
      {
        id: 'act_1',
        role: 'user',
        content: 'Existing question in active chat',
        timestamp: '2026-12-24T00:00:00Z',
      },
      {
        id: 'act_2',
        role: 'assistant',
        content: 'Existing answer in active chat',
        timestamp: '2026-12-24T00:00:01Z',
      },
    ]);

    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ models: [], items: [] }), { status: 200 })),
    );

    render(<ChatWorkspace routeChatId="55555555555555555555555555555555" />, { wrapper });
    expect(screen.getByText('Existing answer in active chat')).toBeInTheDocument();

    const input = screen.getByRole('textbox', { name: 'Prompt' });
    await user.type(input, '/upload{Enter}');

    expect(screen.getByTestId('upload-entry-hint')).toBeInTheDocument();
    expect(screen.getByText('Drop files or type notes to save to your memory')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByTestId('upload-entry-hint')).toBeNull();
    expect(screen.getByText('Existing answer in active chat')).toBeInTheDocument();
  });

  it('gates Verified response badge and suppresses citations on fallback turns', () => {
    const fallbackMessage: ChatMessageDTO = {
      id: 'fb_1',
      role: 'assistant',
      content: 'General knowledge answer.',
      timestamp: '2026-12-24T00:00:00Z',
      knowledge_status: 'general_fallback',
      outside_notes: true,
      citations: [
        { item_id: 'cit_1', chunk_id: 'c1', title: 'Hidden Citation', snippet: 'Must not show' },
      ],
    };

    render(
      <>
        <ChatMessage message={fallbackMessage} />
        <StreamingMessage
          content="Streaming general fallback"
          responseMode="grounded"
          knowledgeStatus="general_fallback"
          outsideNotes={true}
          citations={fallbackMessage.citations}
        />
      </>,
    );

    expect(screen.getByTestId('outside-notes-badge')).toBeInTheDocument();
    expect(screen.getByTestId('outside-notes-notice')).toHaveTextContent(
      'I didn’t find this in your saved knowledge.',
    );
    expect(screen.queryByText('Hidden Citation')).toBeNull();
    expect(screen.queryByText('Verified response')).toBeNull();
  });
});
