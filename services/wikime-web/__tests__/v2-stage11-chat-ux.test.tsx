import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatMessage } from '@/components/chat/ChatMessage';
import { ChatMessageList } from '@/components/chat/ChatMessageList';
import { CitationCardsTray } from '@/components/chat/CitationCardsTray';
import { StreamingMessage } from '@/components/chat/StreamingMessage';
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
}));

vi.mock('sonner', () => ({
  toast: {
    error: vi.fn(),
    success: vi.fn(),
    info: vi.fn(),
    warning: vi.fn(),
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

describe('Phase 11 Stage 11.1 — V2 Chat UX, Verified Delivery & Evidence Inspection', () => {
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
    });
    seedAuthenticatedUser();
  });

  afterEach(() => {
    registerQueryClient(null);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    useAuthStore.getState().clearAuth();
  });

  it('progresses through all v2 SSE stages monotonically, handles unknown stage fallback, stopGeneration, and no duplicate retry', async () => {
    const { wrapper } = createWrapper();
    const controlled = createControlledSseStream();

    const fetchMock = vi.fn(async () => new Response(controlled.stream, { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    const { result } = renderHook(() => useChatStream(), { wrapper });

    let sendPromise!: Promise<void>;
    act(() => {
      sendPromise = result.current.sendMessage('Explain Vault secret rotation');
    });

    await waitFor(() => {
      expect(result.current.isPendingIntent).toBe(true);
      expect(result.current.showProgress).toBe(false);
      expect(result.current.thinkingStage).toBeNull();
    });

    await act(async () => {
      controlled.push(
        'event: intent\ndata: {"intent":"memory_question","response_mode":"grounded","show_progress":true}\n\n',
      );
    });
    await waitFor(() => {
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

    const orderedSequence: Array<{
      stage: string;
      message: string;
      label: string;
    }> = [
      {
        stage: 'understanding',
        message: 'Understanding your question...',
        label: 'Understanding your question',
      },
      {
        stage: 'retrieving',
        message: 'Retrieving saved knowledge...',
        label: 'Checking your saved knowledge',
      },
      {
        stage: 'checking_evidence',
        message: 'Checking evidence sufficiency...',
        label: 'Checking evidence sufficiency',
      },
      {
        stage: 'generating',
        message: 'Drafting grounded answer...',
        label: 'Preparing your answer',
      },
      {
        stage: 'verifying',
        message: 'Verifying citations and accuracy...',
        label: 'Verifying answer',
      },
    ];

    for (const item of orderedSequence) {
      await act(async () => {
        controlled.push(
          `event: status\ndata: ${JSON.stringify({ stage: item.stage, message: item.message })}\n\n`,
        );
      });
      await waitFor(() => {
        expect(result.current.thinkingStage).toBe(item.stage);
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
        screen.getByText(item.label).closest('[data-slot="streaming-status"]'),
      ).toHaveAttribute('data-stage', item.stage);
      expect(document.querySelector('.loader')).toBeInTheDocument();
    }

    expect(
      screen.queryByText('Checking accuracy and citations before displaying'),
    ).not.toBeInTheDocument();

    // Unknown additive stage falls back cleanly without crashing
    await act(async () => {
      controlled.push(
        'event: status\ndata: {"stage":"future_deep_audit","message":"Auditing cross-references..."}\n\n',
      );
    });
    await waitFor(() => {
      expect(result.current.thinkingStage).toBe('unknown');
    });
    expect(result.current.streamingStatus).toBe('Auditing cross-references...');

    // Complete stream and verify retrieval_metadata + snapshot_disclaimer merge on commitTurn
    await act(async () => {
      controlled.push('event: token\ndata: {"token":"Rotate secrets via oci-secret-add."}\n\n');
      controlled.push(
        'event: done\ndata: {"conversation_id":"conv_v2_1","snapshot_disclaimer":"Grounded in verified snapshot checked at 2026-12-14T18:00:00Z.","retrieval_metadata":{"outcome":"partial","missing_information":["Staging vault compartment OCID"]}}\n\n',
      );
      controlled.close();
      await sendPromise;
    });

    const msgs = useChatStore.getState().messages;
    expect(msgs).toHaveLength(2);
    expect(msgs[1].retrieval_metadata).toMatchObject({
      outcome: 'partial',
      missing_information: ['Staging vault compartment OCID'],
      snapshot_disclaimer: 'Grounded in verified snapshot checked at 2026-12-14T18:00:00Z.',
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Verify Stop cancellation commits cleanly and HTTP 500 does not auto-retry
    useChatStore.getState().resetChat();
    const abortMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      const encoder = new TextEncoder();
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(
            encoder.encode(
              'event: status\ndata: {"stage":"verifying","message":"Verifying citations and accuracy..."}\n\n',
            ),
          );
          init?.signal?.addEventListener('abort', () => {
            try {
              controller.error(new DOMException('Aborted', 'AbortError'));
            } catch {
              // ignore
            }
          });
        },
      });
      return new Response(stream, { status: 200 });
    });
    vi.stubGlobal('fetch', abortMock);

    let stopPromise!: Promise<void>;
    await act(async () => {
      stopPromise = result.current.sendMessage('Stop during verifying');
    });
    await waitFor(() => {
      expect(result.current.thinkingStage).toBe('verifying');
    });
    await act(async () => {
      result.current.stopGeneration();
      await stopPromise;
    });
    expect(result.current.streamError).toBeNull();
    expect(result.current.thinkingStage).toBeNull();
    expect(abortMock).toHaveBeenCalledTimes(1);

    // HTTP 503 failure: zero duplicate auto-retries
    const errorFetchMock = vi.fn(async () => {
      return new Response(JSON.stringify({ detail: 'Backend unavailable' }), {
        status: 503,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', errorFetchMock);
    await act(async () => {
      await result.current.sendMessage('Should not retry');
    });
    expect(errorFetchMock).toHaveBeenCalledTimes(1);
    expect(result.current.streamError).toBe('Backend unavailable');
  });

  it('renders progressive approved text with Verified response pill and respects prefers-reduced-motion', () => {
    const matchMediaMock = vi.fn().mockImplementation((query: string) => ({
      matches: query === '(prefers-reduced-motion: reduce)',
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }));
    vi.stubGlobal('matchMedia', matchMediaMock);

    const { container, rerender } = render(
      <StreamingMessage
        content=""
        showProgress
        thinkingStage="verifying"
        streamingStatus="Verifying citations and accuracy..."
      />,
    );

    expect(screen.getByText('Verifying answer')).toBeInTheDocument();

    rerender(
      <StreamingMessage
        content="Approved answer chunk"
        thinkingStage="verifying"
        streamingStatus="Verifying citations and accuracy..."
      />,
    );

    expect(screen.getByText('Verified response')).toBeInTheDocument();
    expect(screen.getByText('Approved answer chunk')).toBeInTheDocument();
    // Under prefers-reduced-motion, ThoughtChain closes immediately without 180ms exit timer
    expect(container.querySelector('.wm-thought-exit')).not.toBeInTheDocument();
  });

  it('inspects backend evidence via GET /api/v1/memories/{id}/evidence/{evidence_id} and renders 404 / source_unavailable states honestly', async () => {
    const user = userEvent.setup();

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (
        url === '/api/v1/memories/mem_1/evidence/ev_1?version_id=ver_2&source_revision_id=rev_3'
      ) {
        return new Response(
          JSON.stringify({
            item_id: 'mem_1',
            evidence_id: 'ev_1',
            excerpt: 'Exact backend-verified paragraph about PgBouncer transaction pooling.',
            contextual_prefix: 'Section: Connection Pooling',
            revision_number: 3,
            version_number: 2,
            source_revision_id: 'rev_3',
            source_created_at: '2026-12-01T10:30:00Z',
            section_heading_path: ['Database Architecture', 'PgBouncer'],
            assertions: [
              {
                assertion_id: 'asrt_1',
                text: 'PgBouncer runs in transaction pooling mode.',
                verification_status: 'VERIFIED',
              },
            ],
            is_historical: false,
            available: true,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }

      if (url.startsWith('/api/v1/memories/mem_deleted/evidence/ev_missing')) {
        return new Response(
          JSON.stringify({
            detail: {
              code: 'EVIDENCE_UNAVAILABLE',
              message: 'Evidence record no longer exists.',
            },
          }),
          { status: 404, headers: { 'Content-Type': 'application/json' } },
        );
      }

      return new Response('{}', { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);

    render(
      <CitationCardsTray
        citations={[
          {
            label: 'E1',
            item_id: 'mem_1',
            chunk_id: 'ev_1',
            version_id: 'ver_2',
            source_revision_id: 'rev_3',
            title: 'PgBouncer Notes',
            filename: 'pgbouncer.md',
            snippet: 'Initial snippet',
            rerank_score: 0.92,
            similarity: 0.89,
            claim_ids: ['C1'],
          },
          {
            label: 'E2',
            item_id: 'mem_deleted',
            chunk_id: 'ev_missing',
            title: 'Deleted Note',
            snippet: 'Snippet before delete',
            similarity: 0.78,
          },
          {
            label: 'E3',
            item_id: 'mem_revoked',
            chunk_id: 'ev_revoked',
            title: 'Private Secret Note',
            snippet: 'Should never be shown when unavailable',
            similarity: 0.99,
            source_unavailable: true,
            reason: 'Source memory was deleted by workspace owner.',
          },
        ]}
      />,
    );

    // Never show certainty percentages
    expect(document.body.textContent).not.toMatch(/%\s*certain/i);
    expect(screen.getByText('0.92')).toBeInTheDocument();
    expect(screen.getByText('E1')).toBeInTheDocument();

    // Card 3: source_unavailable=true hides private excerpt immediately and on expand
    expect(screen.queryByText('Private Secret Note')).not.toBeInTheDocument();
    expect(screen.queryByText('Should never be shown when unavailable')).not.toBeInTheDocument();
    const unavailableHeader = screen.getByRole('button', {
      name: /Source removed or inaccessible/i,
    });
    await user.click(unavailableHeader);
    expect(screen.getByText('Source memory was deleted by workspace owner.')).toBeInTheDocument();
    expect(screen.queryByText('Should never be shown when unavailable')).not.toBeInTheDocument();

    // Card 1: expand and click Inspect evidence
    await user.click(screen.getByRole('button', { name: /PgBouncer Notes/i }));
    expect(fetchMock).not.toHaveBeenCalled();

    await user.click(screen.getByRole('button', { name: /Inspect evidence/i }));
    expect(
      await screen.findByText(
        'Exact backend-verified paragraph about PgBouncer transaction pooling.',
      ),
    ).toBeInTheDocument();
    expect(screen.getByText('Database Architecture › PgBouncer')).toBeInTheDocument();
    expect(screen.getByText('Section: Connection Pooling')).toBeInTheDocument();
    expect(screen.getByText('Revision 3')).toBeInTheDocument();
    expect(screen.getByText('v2')).toBeInTheDocument();
    expect(screen.getByText('Saved 2026-12-01')).toBeInTheDocument();
    expect(screen.getByText('PgBouncer runs in transaction pooling mode.')).toBeInTheDocument();
    expect(screen.getByText('C1')).toBeInTheDocument();

    // Card 2: expand and click Inspect evidence -> 404 EVIDENCE_UNAVAILABLE
    await user.click(screen.getByRole('button', { name: /Deleted Note/i }));
    await user.click(screen.getByRole('button', { name: /Inspect evidence/i }));
    expect(
      await screen.findByText('Source evidence is unavailable or deleted.'),
    ).toBeInTheDocument();
  });

  it('renders partial answers, conflicts, snapshot_disclaimer, KNOWLEDGE_CHANGED errors, Hinglish text, temporary mode, and keyboard clarification', async () => {
    const user = userEvent.setup();
    const onSelectClarification = vi.fn();

    const { rerender } = render(
      <ChatMessage
        message={{
          id: 'msg_partial',
          role: 'assistant',
          content: 'Haan, primary DB rotation script `rotate.sh` se hota hai.',
          timestamp: '2026-12-14T18:00:00Z',
          retrieval_metadata: {
            outcome: 'partial',
            missing_information: ['Disaster recovery region password policy'],
            conflicts: ['Runbook v1 says 30 days TTL; Runbook v2 says 90 days TTL.'],
            snapshot_disclaimer: 'Grounded in verified snapshot checked at 2026-12-14T18:00:00Z.',
          },
        }}
      />,
    );

    expect(screen.getByText('Partial answer')).toBeInTheDocument();
    expect(screen.getByText(/Haan, primary DB rotation script/)).toBeInTheDocument();
    expect(screen.getByText('Missing from saved knowledge')).toBeInTheDocument();
    expect(screen.getByText('Disaster recovery region password policy')).toBeInTheDocument();
    expect(screen.getByText('Source disagreements')).toBeInTheDocument();
    expect(
      screen.getByText('Runbook v1 says 30 days TTL; Runbook v2 says 90 days TTL.'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('Grounded in verified snapshot checked at 2026-12-14T18:00:00Z.'),
    ).toBeInTheDocument();

    // KNOWLEDGE_CHANGED error rendering
    rerender(
      <ChatMessage
        message={{
          id: 'msg_err_changed',
          role: 'assistant',
          status: 'error',
          content:
            'Saved knowledge was updated or deleted while preparing your answer. Please retry.',
          timestamp: '2026-12-14T18:01:00Z',
          retrieval_metadata: {
            error_code: 'KNOWLEDGE_CHANGED',
          },
        }}
      />,
    );

    const alertEl = screen.getByRole('alert');
    expect(alertEl).toHaveTextContent('Knowledge updated');
    expect(alertEl).toHaveTextContent('KNOWLEDGE_CHANGED');
    expect(alertEl).toHaveTextContent(/Retry your question/i);

    // Keyboard-accessible clarification selection
    rerender(
      <ChatMessage
        message={{
          id: 'msg_clr',
          role: 'assistant',
          status: 'clarification',
          content: 'Kaunsa environment?',
          timestamp: '2026-12-14T18:02:00Z',
          clarification: {
            request_id: 'clr_kb_1',
            question: 'Kaunsa environment?',
            options: ['Production', 'Staging'],
          },
        }}
        onSelectClarificationOption={onSelectClarification}
      />,
    );

    const prodButton = screen.getByRole('button', { name: 'Production' });
    prodButton.focus();
    expect(prodButton).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(onSelectClarification).toHaveBeenCalledWith('Production');

    // Temporary mode isolation: conversation_id omitted and not stored in chatStore
    useUIStore.setState({ isIncognitoMode: true });
    useChatStore.getState().resetChat();
    const { wrapper, client } = createWrapper();
    const capturedBodies: Array<Record<string, unknown>> = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
        capturedBodies.push(JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>);
        return new Response(
          createSseStream([
            'event: token\ndata: {"token":"Temporary verified reply."}\n\n',
            'event: done\ndata: {"conversation_id":"should_not_persist","snapshot_disclaimer":"Verified temporary snapshot."}\n\n',
          ]),
          { status: 200 },
        );
      }),
    );

    const { result } = renderHook(() => useChatStream(), { wrapper });
    await act(async () => {
      await result.current.sendMessage('Temp mode question');
    });

    expect(useChatStore.getState().conversationId).toBeNull();
    expect(capturedBodies[0].temporary).toBe(true);
    expect(capturedBodies[0].conversation_id).toBeUndefined();

    render(
      <QueryClientProvider client={client}>
        <ChatMessageList />
      </QueryClientProvider>,
    );
    expect(screen.getByText('Temporary verified reply.')).toBeInTheDocument();
    expect(screen.getByText('Verified temporary snapshot.')).toBeInTheDocument();
  });
});
