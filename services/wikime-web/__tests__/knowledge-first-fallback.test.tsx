import React from 'react';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ChatComposer } from '@/components/chat/ChatComposer';
import { ChatMessage } from '@/components/chat/ChatMessage';
import type { ChatMessageDTO } from '@/lib/dtos';

describe('Knowledge-first per-message general fallback & status badges', () => {
  it('defaults allowGeneralKnowledge to false and resets to false after submission', async () => {
    const onSubmit = vi.fn().mockResolvedValue(true);
    render(<ChatComposer onSubmit={onSubmit} />);

    const checkbox = screen.getByRole('checkbox', {
      name: /allow general knowledge for this message/i,
    }) as HTMLInputElement;
    expect(checkbox.checked).toBe(false);

    // Enable for this message only
    fireEvent.click(checkbox);
    expect(checkbox.checked).toBe(true);

    const textbox = screen.getByRole('textbox');
    fireEvent.change(textbox, { target: { value: 'What is quicksort average complexity?' } });
    fireEvent.keyDown(textbox, { key: 'Enter', code: 'Enter' });

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1));
    expect(onSubmit.mock.calls[0][0].allowGeneralKnowledge).toBe(true);

    // Must reset immediately so next turn cannot inherit permission
    await waitFor(() => expect(checkbox.checked).toBe(false));
  });

  it('renders Outside your notes badge and suppresses citations on general_fallback', () => {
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
    expect(screen.queryByText('Should not render')).toBeNull();
  });

  it('renders Limited search badge when knowledge_status is search_degraded', () => {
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
  });
});
