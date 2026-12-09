import React from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ChatComposer } from '@/components/chat/ChatComposer';
import { ModeSwitcher } from '@/components/chat/ModeSwitcher';
import { useUIStore } from '@/stores/uiStore';

function renderComposer(onSubmit = vi.fn()) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <ChatComposer onSubmit={onSubmit} />
      <ModeSwitcher />
    </QueryClientProvider>,
  );
  return onSubmit;
}

beforeEach(() => {
  useUIStore.setState({ composerMode: 'chat', isThinkModeActive: false });
});

describe('ChatComposer', () => {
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

  it('grows into a card on Shift+Enter and keeps the newline', async () => {
    const user = userEvent.setup();
    const onSubmit = renderComposer();
    await user.type(screen.getByRole('textbox'), 'line one{Shift>}{Enter}{/Shift}line two');
    expect(document.querySelector('form')).toHaveAttribute('data-state', 'expanded');
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Expand composer' })).toBeInTheDocument();
  });

  it('expands with an attachment preview and removes it again', async () => {
    const user = userEvent.setup();
    URL.createObjectURL = vi.fn(() => 'blob:preview');
    URL.revokeObjectURL = vi.fn();
    renderComposer();
    const file = new File(['x'], 'ui.png', { type: 'image/png' });
    await user.upload(screen.getByTestId('composer-file-input'), file);
    expect(document.querySelector('form')).toHaveAttribute('data-state', 'expanded');
    expect(screen.getByAltText('ui.png')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Remove attachment' }));
    expect(screen.queryByAltText('ui.png')).not.toBeInTheDocument();
    expect(document.querySelector('form')).toHaveAttribute('data-state', 'compact');
  });

  it('switches placeholder and submit label in Capture mode via click and keyboard', async () => {
    const user = userEvent.setup();
    renderComposer();
    const chatTab = screen.getByRole('tab', { name: 'Chat' });
    chatTab.focus();
    await user.keyboard('{ArrowRight}');
    expect(useUIStore.getState().composerMode).toBe('capture');
    expect(screen.getByRole('tab', { name: 'Capture' })).toHaveFocus();
    expect(screen.getByPlaceholderText('Paste a link or jot a note')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save capture' })).toBeInTheDocument();
  });

  it('reflects the Think mode from the store in the reasoning pill', () => {
    useUIStore.setState({ isThinkModeActive: true });
    renderComposer();
    expect(screen.getByRole('button', { name: 'Reasoning mode: Think' })).toBeInTheDocument();
  });
});
