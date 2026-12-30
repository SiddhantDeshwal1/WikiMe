import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useChatStream } from '@/hooks/useChatStream';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useUIStore } from '@/stores/uiStore';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => '/chat',
}));

function createDoneStream(): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(
        encoder.encode(
          'event: done\ndata: {"finish_reason":"stop","knowledge_status":"supported","citations":[]}\n\n',
        ),
      );
      controller.close();
    },
  });
}

describe('useChatStream temporaryHistory follow-up grounding & error filtering', () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    useChatStore.getState().resetChat();
    useUIStore.setState({
      isIncognitoMode: true,
      isThinkModeActive: false,
      modelProfile: 'everyday',
      effort: 'low',
    });
    useAuthStore.getState().setSession({
      access_token: 'jwt-test-token',
      token_type: 'bearer',
      expires_in: 900,
      user: { id: 'u1', email: 'test@wikime.dev', display_name: 'Test' },
      workspace: { id: 'ws1', org_id: 'org1', name: 'Personal', role: 'owner' },
    });
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it('drops failed/error/empty turns and forwards compact grounded citations and metadata', async () => {
    useChatStore.setState({
      messages: [
        {
          id: 'm1',
          role: 'user',
          content: 'What plugins did I store for Claude?',
          timestamp: '2026-12-30T10:00:00Z',
          status: 'done',
        },
        {
          id: 'm2',
          role: 'assistant',
          content: 'You saved Shadcn and Framer.',
          timestamp: '2026-12-30T10:00:01Z',
          status: 'done',
          retrieval_metadata: {
            knowledge_status: 'supported',
            outside_notes: false,
            interaction_kind: 'answer',
          },
          citations: [
            {
              item_id: 'item-1',
              item_version_id: 'ver-1',
              section_id: 'sec-1',
              chunk_id: 'chk-1',
              title: 'Claude Code Plugins',
              section_heading: 'Frontend',
              section_heading_path: ['Claude Code Plugins', 'Frontend'],
              snippet: 'Should be omitted from compact history payload',
            },
            {
              item_id: 'item-unavailable',
              chunk_id: 'chk-gone',
              source_unavailable: true,
              title: 'Deleted Note',
              snippet: '',
            },
          ],
        },
        {
          id: 'm3',
          role: 'assistant',
          content: 'Error reply should be excluded',
          timestamp: '2026-12-30T10:00:02Z',
          status: 'error',
        },
        {
          id: 'm4',
          role: 'assistant',
          content: '   ',
          timestamp: '2026-12-30T10:00:03Z',
          status: 'done',
        },
      ],
    });

    let capturedBody: Record<string, unknown> | null = null;
    globalThis.fetch = vi.fn(async (_input, init) => {
      capturedBody = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      return new Response(createDoneStream(), {
        status: 200,
        headers: { 'Content-Type': 'text/event-stream' },
      });
    }) as typeof fetch;

    const { result } = renderHook(() => useChatStream());
    await act(async () => {
      await result.current.sendMessage('Tell me more about it');
    });

    expect(capturedBody).not.toBeNull();
    const history = (capturedBody as { history?: Array<Record<string, unknown>> } | null)?.history;
    expect(history).toHaveLength(2);
    expect(history?.[0]).toEqual({
      role: 'user',
      content: 'What plugins did I store for Claude?',
    });
    expect(history?.[1]).toEqual({
      role: 'assistant',
      content: 'You saved Shadcn and Framer.',
      retrieval_metadata: {
        knowledge_status: 'supported',
        outside_notes: false,
        interaction_kind: 'answer',
      },
      citations: [
        {
          item_id: 'item-1',
          item_version_id: 'ver-1',
          section_id: 'sec-1',
          chunk_id: 'chk-1',
          title: 'Claude Code Plugins',
          section_heading: 'Frontend',
          section_heading_path: ['Claude Code Plugins', 'Frontend'],
        },
      ],
    });
  });
});
