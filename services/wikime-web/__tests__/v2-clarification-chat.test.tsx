import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { toast } from 'sonner';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import ChatPage from '@/app/(dashboard)/chat/page';
import { ChatMessageList } from '@/components/chat/ChatMessageList';
import { useChatStream } from '@/hooks/useChatStream';
import { registerQueryClient } from '@/lib/apiClient';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';

const mockPush = vi.fn();

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: mockPush }),
  usePathname: () => '/chat',
  useParams: () => ({}),
}));

vi.mock('sonner', () => ({
  toast: {
    error: vi.fn(),
    success: vi.fn(),
    info: vi.fn(),
    warning: vi.fn(),
  },
}));

vi.mock('@/hooks/useIngest', () => ({
  useIngest: () => ({
    activeDrafts: [],
    activeDraftId: null,
    setActiveDraftId: vi.fn(),
    isSubmitting: false,
    submitIngest: vi.fn(),
  }),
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

describe('V2 Clarification SSE, UI, and Continuation', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useChatStore.getState().resetChat();
    useIngestStore.getState().resetIngests();
    useUIStore.setState({
      isIncognitoMode: false,
      isThinkModeActive: false,
      isLibraryDrawerOpen: false,
      isHistoryDrawerOpen: false,
      isSearchModalOpen: false,
      composerMode: 'chat',
    });
    seedAuthenticatedUser();
  });

  afterEach(() => {
    registerQueryClient(null);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    useAuthStore.getState().clearAuth();
  });

  it('renders clarification question and options without error toast, ends streaming, and preserves user turn', async () => {
    const { client, wrapper } = createWrapper();
    const sseBody = createSseStream([
      'event: status\ndata: {"stage":"preparing","message":"Checking context..."}\n\n',
      'event: clarification\ndata: {"request_id":"clr_1","question":"Which environment are you asking about?","options":["Production","Staging"]}\n\n',
      'event: done\ndata: {"conversation_id":"conv_clr_1","finish_reason":"clarification"}\n\n',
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
      await result.current.sendMessage('How do we rotate the DB password?');
    });

    await waitFor(() => {
      expect(useChatStore.getState().isStreaming).toBe(false);
    });

    const state = useChatStore.getState();
    expect(state.conversationId).toBe('conv_clr_1');
    expect(state.messages).toHaveLength(2);
    expect(state.messages[0]).toMatchObject({
      role: 'user',
      content: 'How do we rotate the DB password?',
    });
    expect(state.messages[1]).toMatchObject({
      role: 'assistant',
      status: 'clarification',
      content: 'Which environment are you asking about?',
      clarification: {
        request_id: 'clr_1',
        question: 'Which environment are you asking about?',
        options: ['Production', 'Staging'],
      },
      retrieval_metadata: {
        interaction_kind: 'clarification',
        clarification: {
          request_id: 'clr_1',
          question: 'Which environment are you asking about?',
          options: ['Production', 'Staging'],
        },
      },
    });
    expect(toast.error).not.toHaveBeenCalled();
    expect(result.current.streamError).toBeNull();

    render(
      <QueryClientProvider client={client}>
        <ChatMessageList
          streamingStatus={result.current.streamingStatus}
          thinkingStage={result.current.thinkingStage}
          streamError={result.current.streamError}
        />
      </QueryClientProvider>,
    );

    expect(screen.getByText('How do we rotate the DB password?')).toBeInTheDocument();
    expect(screen.getByText('Clarification needed')).toBeInTheDocument();
    expect(screen.getByText('Which environment are you asking about?')).toBeInTheDocument();
    expect(screen.getByRole('group', { name: 'Clarification options' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Production' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Staging' })).toBeEnabled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('safely ignores unknown additive SSE events including malformed JSON payloads', async () => {
    const { wrapper } = createWrapper();
    const sseBody = createSseStream([
      'event: planner_trace\ndata: {"step":"intent_check","score":0.94}\n\n',
      'event: future_signal\ndata: {not-valid-json\n\n',
      'event: status\ndata: {"stage":"generating","message":"Generating answer..."}\n\n',
      'event: token\ndata: {"token":"Use the Vault rotation script."}\n\n',
      'event: unknown_trailing_event\ndata: {"extra":true}\n\n',
      'event: done\ndata: {"conversation_id":"conv_unk_1","status":"completed"}\n\n',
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
      await result.current.sendMessage('How does rotation work?');
    });

    await waitFor(() => {
      expect(useChatStore.getState().isStreaming).toBe(false);
    });

    const state = useChatStore.getState();
    expect(state.messages).toHaveLength(2);
    expect(state.messages[1].content).toBe('Use the Vault rotation script.');
    expect(toast.error).not.toHaveBeenCalled();
    expect(result.current.streamError).toBeNull();
  });

  it('sends persistent continuation on option click, streams grounded answer + citations, and disables older options', async () => {
    const user = userEvent.setup();
    const { client } = createWrapper();

    const capturedBodies: Array<Record<string, unknown>> = [];
    let callIdx = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/v1/chat/capabilities')) {
        return new Response(JSON.stringify({}), { status: 200 });
      }
      callIdx += 1;
      capturedBodies.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>);

      if (callIdx === 1) {
        return new Response(
          createSseStream([
            'event: clarification\ndata: {"request_id":"clr_2","question":"Which DB service do you mean?","options":["PostgreSQL","Redis"]}\n\n',
            'event: done\ndata: {"conversation_id":"conv_persist_9","finish_reason":"clarification"}\n\n',
          ]),
          { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
        );
      }

      return new Response(
        createSseStream([
          'event: status\ndata: {"stage":"retrieving","message":"Retrieving saved knowledge..."}\n\n',
          'event: token\ndata: {"token":"Rotate PostgreSQL via Vault."}\n\n',
          'event: citation\ndata: {"item_id":"mem_pg_1","chunk_id":"chk_pg_1","title":"PG Rotation Runbook","filename":"pg-rotate.md","snippet":"Run vault rotate for postgres.","similarity":0.93}\n\n',
          'event: done\ndata: {"conversation_id":"conv_persist_9","status":"completed"}\n\n',
        ]),
        { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <QueryClientProvider client={client}>
        <ChatPage />
      </QueryClientProvider>,
    );

    const textbox = screen.getByRole('textbox', { name: 'Prompt' });
    await user.type(textbox, 'How do I rotate credentials?{enter}');

    const pgOptionBtn = await screen.findByRole('button', { name: 'PostgreSQL' });
    const redisOptionBtn = screen.getByRole('button', { name: 'Redis' });
    expect(pgOptionBtn).toBeEnabled();
    expect(redisOptionBtn).toBeEnabled();

    await user.click(pgOptionBtn);

    await waitFor(() => {
      expect(screen.getByText('Rotate PostgreSQL via Vault.')).toBeInTheDocument();
    });

    expect(capturedBodies).toHaveLength(2);
    expect(capturedBodies[0].conversation_id).toBeUndefined();
    expect(capturedBodies[0].history).toBeUndefined();
    expect(capturedBodies[1]).toMatchObject({
      query: 'PostgreSQL',
      conversation_id: 'conv_persist_9',
      temporary: false,
    });
    expect(capturedBodies[1].history).toBeUndefined();

    // Prior turns preserved and older clarification options disabled after follow-up
    expect(screen.getByText('How do I rotate credentials?')).toBeInTheDocument();
    expect(screen.getByText('Which DB service do you mean?')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'PostgreSQL' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Redis' })).toBeDisabled();
    expect(screen.getByText('PG Rotation Runbook')).toBeInTheDocument();
  });

  it('renders clarification card and options cleanly when reloaded via loadConversation', async () => {
    const { client, wrapper } = createWrapper();
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          id: 'conv_reload_1',
          title: 'Clarification Thread',
          timestamp: '2026-12-14T15:00:00Z',
          messages: [
            {
              id: 'msg_u1',
              role: 'user',
              content: 'Show deployment steps',
              status: 'completed',
              timestamp: '2026-12-14T15:00:00Z',
            },
            {
              id: 'msg_a1',
              role: 'assistant',
              content: 'Which target service are you deploying?',
              status: 'completed',
              timestamp: '2026-12-14T15:00:02Z',
              retrieval_metadata: {
                interaction_kind: 'clarification',
                clarification: {
                  request_id: 'clr_reload_1',
                  question: 'Which target service are you deploying?',
                  options: ['wikime-backend', 'wikime-web'],
                },
              },
            },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useChatStream(), { wrapper });

    await act(async () => {
      await result.current.loadConversation('conv_reload_1');
    });

    render(
      <QueryClientProvider client={client}>
        <ChatMessageList />
      </QueryClientProvider>,
    );

    expect(screen.getByText('Clarification needed')).toBeInTheDocument();
    expect(screen.getByText('Which target service are you deploying?')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'wikime-backend' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'wikime-web' })).toBeEnabled();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('keeps temporary clarification in memory, omits conversation_id, and passes history on continuation', async () => {
    useUIStore.setState({ isIncognitoMode: true });
    const { wrapper } = createWrapper();

    const capturedBodies: Array<Record<string, unknown>> = [];
    let callIdx = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/v1/chat/capabilities')) {
        return new Response(JSON.stringify({}), { status: 200 });
      }
      callIdx += 1;
      capturedBodies.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>);

      if (callIdx === 1) {
        return new Response(
          createSseStream([
            'event: clarification\ndata: {"request_id":"clr_tmp_1","question":"Do you mean v1 or v2 API?","options":["v1","v2"]}\n\n',
            'event: done\ndata: {"conversation_id":"should_not_persist","finish_reason":"clarification"}\n\n',
          ]),
          { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
        );
      }

      return new Response(
        createSseStream([
          'event: token\ndata: {"token":"The v2 API streams via SSE."}\n\n',
          'event: done\ndata: {"status":"completed"}\n\n',
        ]),
        { status: 200, headers: { 'Content-Type': 'text/event-stream' } },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useChatStream(), { wrapper });

    await act(async () => {
      await result.current.sendMessage('How does the chat endpoint respond?');
    });

    await waitFor(() => {
      expect(useChatStore.getState().isStreaming).toBe(false);
    });

    expect(useChatStore.getState().conversationId).toBeNull();
    expect(capturedBodies[0].temporary).toBe(true);
    expect(capturedBodies[0].conversation_id).toBeUndefined();

    await act(async () => {
      await result.current.sendMessage('v2');
    });

    await waitFor(() => {
      expect(useChatStore.getState().isStreaming).toBe(false);
    });

    expect(useChatStore.getState().conversationId).toBeNull();
    expect(capturedBodies[1].temporary).toBe(true);
    expect(capturedBodies[1].conversation_id).toBeUndefined();
    expect(capturedBodies[1].query).toBe('v2');
    expect(capturedBodies[1].history).toEqual([
      {
        role: 'user',
        content: 'How does the chat endpoint respond?',
      },
      {
        role: 'assistant',
        content: 'Do you mean v1 or v2 API?',
        retrieval_metadata: {
          interaction_kind: 'clarification',
          clarification: {
            request_id: 'clr_tmp_1',
            question: 'Do you mean v1 or v2 API?',
            options: ['v1', 'v2'],
          },
        },
      },
    ]);

    const finalMessages = useChatStore.getState().messages;
    expect(finalMessages).toHaveLength(4);
    expect(finalMessages[3].content).toBe('The v2 API streams via SSE.');
  });
});
