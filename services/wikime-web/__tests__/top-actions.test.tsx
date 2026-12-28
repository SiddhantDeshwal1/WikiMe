import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { TopActions } from '@/components/layout/TopActions';
import { useChatStore } from '@/stores/chatStore';
import { useUIStore } from '@/stores/uiStore';

let mockPathname = '/chat';

vi.mock('next/navigation', () => ({
  usePathname: () => mockPathname,
}));

beforeEach(() => {
  mockPathname = '/chat';
  useUIStore.setState({ isIncognitoMode: false });
  useChatStore.getState().resetChat();
});

describe('TopActions', () => {
  it('renders a single temporary-chat control that toggles incognito mode when chat is idle', async () => {
    const user = userEvent.setup();
    render(<TopActions />);
    const buttons = screen.getAllByRole('button');
    expect(buttons).toHaveLength(1);
    expect(buttons[0]).toHaveAttribute('aria-pressed', 'false');
    await user.click(buttons[0]);
    expect(useUIStore.getState().isIncognitoMode).toBe(true);
    expect(buttons[0]).toHaveAttribute('aria-pressed', 'true');
  });

  it('hides temporary-chat control once a chat has started and restores it on reset', () => {
    const { container, rerender } = render(<TopActions />);
    expect(screen.getByRole('button', { name: 'Temporary chat' })).toBeInTheDocument();

    useChatStore.getState().appendUserMessage('Hello WikiMe');
    rerender(<TopActions />);
    expect(container).toBeEmptyDOMElement();

    useChatStore.getState().resetChat();
    rerender(<TopActions />);
    expect(screen.getByRole('button', { name: 'Temporary chat' })).toBeInTheDocument();
  });

  it('hides temporary-chat control on existing /chat/[chatId] routes', () => {
    mockPathname = '/chat/11111111111111111111111111111111';
    const { container } = render(<TopActions />);
    expect(container).toBeEmptyDOMElement();
  });
});
