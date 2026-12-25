import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ChatComposer } from '@/components/chat/ChatComposer';
import { ChatMessage } from '@/components/chat/ChatMessage';
import { StreamingMessage } from '@/components/chat/StreamingMessage';
import type { ChatMessageDTO } from '@/lib/dtos';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => '/chat',
}));

describe('Knowledge-first automatic labeled fallback & status badges', () => {
  it('removes the manual general-knowledge checkbox and submits without allowGeneralKnowledge', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true);
    render(<ChatComposer onSubmit={onSubmit} />);

    expect(
      screen.queryByRole('checkbox', {
        name: /allow general knowledge for this message/i,
      }),
    ).toBeNull();

    const textbox = screen.getByRole('textbox');
    fireEvent.change(textbox, { target: { value: 'What is quicksort average complexity?' } });
    fireEvent.keyDown(textbox, { key: 'Enter', code: 'Enter' });

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0].allowGeneralKnowledge).toBeUndefined();
  });

  it('renders Outside your notes badge, not-found notice, and suppresses citations on general_fallback', () => {
    const msg: ChatMessageDTO = {
      id: 'm1',
      role: 'assistant',
      content: 'Quicksort averages O(n log n).',
      timestamp: '2026-12-22T09:00:00Z',
      citations: [
        {
          item_id: 'i1',
          version_id: 'v1',
          chunk_id: 'c1',
          chunk_index: 0,
          title: 'Should not render',
          snippet: 'Should not render',
        },
      ],
      retrieval_metadata: {
        knowledge_status: 'general_fallback',
        outside_notes: true,
      },
    };

    render(<ChatMessage message={msg} />);
    expect(screen.getByTestId('outside-notes-badge')).toHaveTextContent('Outside your notes');
    expect(screen.getByTestId('outside-notes-notice')).toHaveTextContent(
      'I didn’t find this in your saved knowledge.',
    );
    expect(screen.queryByText('Should not render')).toBeNull();
  });

  it('renders distinct Limited search badge and notice when knowledge_status is search_degraded', () => {
    const msg: ChatMessageDTO = {
      id: 'm2',
      role: 'assistant',
      content: 'Saved-knowledge search is temporarily limited.',
      timestamp: '2026-12-22T09:00:00Z',
      retrieval_metadata: {
        knowledge_status: 'search_degraded',
      },
    };

    render(<ChatMessage message={msg} />);
    expect(screen.getByTestId('search-degraded-badge')).toHaveTextContent('Limited search');
    expect(screen.getByTestId('search-degraded-notice')).toBeInTheDocument();
    expect(screen.queryByTestId('outside-notes-badge')).toBeNull();
  });

  it('hides Verified response pill and suppresses citations during fallback/degraded/conversational streaming', () => {
    const citations = [
      {
        item_id: 'i1',
        chunk_id: 'c1',
        title: 'Suppressed source',
        snippet: 'Should stay hidden',
      },
    ];

    const { rerender } = render(
      <StreamingMessage content="Hello!" responseMode="conversational" citations={citations} />,
    );
    expect(screen.queryByText('Verified response')).toBeNull();

    rerender(
      <StreamingMessage
        content="General fallback answer"
        responseMode="grounded"
        knowledgeStatus="general_fallback"
        outsideNotes={true}
        citations={citations}
      />,
    );
    expect(screen.queryByText('Verified response')).toBeNull();
    expect(screen.getByTestId('streaming-outside-notes-badge')).toHaveTextContent(
      'Outside your notes',
    );
    expect(screen.queryByText('Suppressed source')).toBeNull();

    rerender(
      <StreamingMessage
        content="Degraded answer"
        responseMode="grounded"
        knowledgeStatus="search_degraded"
      />,
    );
    expect(screen.queryByText('Verified response')).toBeNull();
    expect(screen.getByTestId('streaming-search-degraded-badge')).toHaveTextContent(
      'Limited search',
    );

    rerender(
      <StreamingMessage
        content="Verified note answer"
        responseMode="grounded"
        knowledgeStatus="supported"
        citations={citations}
      />,
    );
    expect(screen.getByText('Verified response')).toBeInTheDocument();
    expect(screen.getByText('Suppressed source')).toBeInTheDocument();
  });
});
