import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PromptInput } from '@/components/ui/ai-chat-input';
import { PlanetaryHorizonBg } from '@/components/chat/PlanetaryHorizonBg';
import ChatPage from '@/app/(dashboard)/chat/page';
import { useChatStore } from '@/stores/chatStore';
import { useUIStore } from '@/stores/uiStore';

const mockSendMessage = vi.fn().mockResolvedValue(undefined);
const mockStopGeneration = vi.fn();

vi.mock('@/hooks/useChatStream', () => ({
  useChatStream: () => ({
    isStreaming: false,
    streamingStatus: '',
    thinkingStage: null,
    streamError: null,
    sendMessage: mockSendMessage,
    stopGeneration: mockStopGeneration,
  }),
}));

vi.mock('@/hooks/useIngest', () => ({
  useIngest: () => ({
    activeDrafts: [],
    activeDraftId: null,
    setActiveDraftId: vi.fn(),
  }),
}));

describe('V1_039 Phase 1 Chat UI', () => {
  beforeEach(() => {
    useChatStore.getState().resetChat();
    useUIStore.setState({ isIncognitoMode: false, composerMode: 'chat' });
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('increases collapsed PromptInput height cleanly while preserving expanded height', async () => {
    const user = userEvent.setup();
    render(<PromptInput />);

    const promptRoot = document.querySelector('[data-state]') as HTMLElement;
    const textarea = screen.getByRole('textbox', { name: 'Prompt' });
    const card = textarea.closest('div.relative.z-10') as HTMLElement;
    const actionBtn = screen.getByRole('button', { name: 'Use voice input' });

    expect(promptRoot).toHaveAttribute('data-state', 'compact');
    expect(card).toHaveStyle({ minHeight: '58px' });
    expect(Number.parseInt(card.style.minHeight, 10)).toBeGreaterThan(48);
    expect(textarea).toHaveStyle({ minHeight: '56px' });
    expect(actionBtn).toHaveClass('bottom-3', 'right-2.5');

    await user.click(textarea);
    expect(promptRoot).toHaveAttribute('data-state', 'expanded');
    expect(Number.parseInt(card.style.minHeight, 10)).toBeGreaterThanOrEqual(116);
    expect(textarea).toHaveStyle({ minHeight: '68px' });
    expect(actionBtn).toHaveClass('bottom-2', 'right-2');
  });

  it('shows stacked-cards overlay on multi-file drag and adds interactive thumbnails with stack counter on drop', async () => {
    let urlSeq = 0;
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      urlSeq += 1;
      return `blob:drag-img-${urlSeq}`;
    });
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});

    render(<PromptInput />);

    const promptRoot = document.querySelector('[data-state]') as HTMLElement;
    const img1 = new File(['a'], 'one.png', { type: 'image/png' });
    const img2 = new File(['b'], 'two.png', { type: 'image/png' });
    const img3 = new File(['c'], 'three.png', { type: 'image/png' });

    const multiDragTransfer = {
      items: [
        { kind: 'file', type: 'image/png' },
        { kind: 'file', type: 'image/png' },
        { kind: 'file', type: 'image/png' },
      ],
      files: [img1, img2, img3],
      types: ['Files'],
      dropEffect: 'none',
    };

    fireEvent.dragEnter(promptRoot, { dataTransfer: multiDragTransfer });

    const overlay = document.querySelector('[data-drag-stacking="true"]') as HTMLElement;
    expect(overlay).toBeInTheDocument();
    expect(overlay).toHaveAttribute('data-drag-count', '3');
    expect(overlay).toHaveTextContent('Drop 3 files to attach');

    fireEvent.dragLeave(promptRoot, { dataTransfer: multiDragTransfer });
    expect(document.querySelector('[data-drag-stacking="true"]')).not.toBeInTheDocument();

    // Single file drag shows single-item indicator, then multi-file drop attaches all 3
    fireEvent.dragOver(promptRoot, {
      dataTransfer: {
        items: [{ kind: 'file', type: 'image/png' }],
        files: [img1],
        types: ['Files'],
        dropEffect: 'none',
      },
    });
    expect(document.querySelector('[data-drag-stacking="true"]')).toHaveTextContent(
      'Drop image to attach',
    );

    fireEvent.drop(promptRoot, { dataTransfer: multiDragTransfer });

    expect(document.querySelector('[data-drag-stacking="true"]')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Preview one.png' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Preview two.png' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Preview three.png' })).toBeInTheDocument();

    const stackPill = document.querySelector('[data-attachment-stack-count="3"]');
    expect(stackPill).toBeInTheDocument();
    expect(stackPill).toHaveTextContent('3 files');
  });

  it('renders static GPU-free PlanetaryHorizonBg with zero SVG blur filters across idle and active chat', async () => {
    const user = userEvent.setup();
    const { container, rerender } = render(<PlanetaryHorizonBg />);

    const bgRoot = container.firstElementChild as HTMLElement;
    expect(bgRoot).toHaveAttribute('data-planetary-static', 'true');
    expect(bgRoot).toHaveAttribute('data-planetary-paused', 'false');
    expect(container.querySelector('feGaussianBlur')).not.toBeInTheDocument();
    expect(container.querySelector('g.wm-planetary-drift')).not.toBeInTheDocument();
    expect(container.querySelector('g.wm-planetary-crest')).not.toBeInTheDocument();

    rerender(<PlanetaryHorizonBg paused />);
    expect(bgRoot).toHaveAttribute('data-planetary-paused', 'true');

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const chatRender = render(
      <QueryClientProvider client={queryClient}>
        <ChatPage />
      </QueryClientProvider>,
    );

    const pageHorizon = chatRender.container.querySelector(
      '[data-planetary-static="true"]',
    ) as HTMLElement;
    expect(pageHorizon).toHaveAttribute('data-planetary-paused', 'false');
    expect(chatRender.container.querySelector('feGaussianBlur')).not.toBeInTheDocument();

    const input = screen.getByRole('textbox', { name: 'Prompt' });
    await user.type(input, 'First prompt in workspace');
    await act(async () => {
      await user.keyboard('{Enter}');
    });

    await waitFor(() => {
      expect(mockSendMessage).toHaveBeenCalledWith('First prompt in workspace');
    });
    expect(pageHorizon).toHaveAttribute('data-planetary-paused', 'true');
  });
});
