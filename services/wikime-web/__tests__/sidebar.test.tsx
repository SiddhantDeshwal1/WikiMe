import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { Sidebar } from '@/components/layout/Sidebar';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useUIStore } from '@/stores/uiStore';

const mockPush = vi.fn();
let mockPathname = '/chat';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: mockPush }),
  usePathname: () => mockPathname,
}));

beforeAll(() => {
  if (typeof globalThis.ResizeObserver === 'undefined') {
    globalThis.ResizeObserver = class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
  }
});

function renderWithQuery(ui: React.ReactElement) {
  const client = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
      },
    },
  });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function seedAuthenticatedUser() {
  useAuthStore.getState().setSession({
    access_token: 'test-token',
    token_type: 'bearer',
    expires_in: 900,
    user: { id: 'usr_1', email: 'owner@wikime.dev', display_name: 'Owner' },
    workspace: { id: 'ws_1', org_id: 'org_1', name: 'Research Lab', role: 'owner' },
  });
}

function mockSidebarEndpoints(options?: {
  conversations?: Array<{ id: string; title: string; timestamp: string }>;
  conflicts?: Array<{ conflict_id: string; resolution_status: string }>;
  deadReports?: Array<{ id: string }>;
  todayTokens?: number;
}) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input.toString();
    if (url.startsWith('/api/v1/usage/tokens')) {
      return new Response(
        JSON.stringify({
          period_days: 365,
          start_date: '2026-01-01',
          end_date: '2026-12-13',
          total_tokens: 12000,
          prompt_tokens: 8000,
          completion_tokens: 4000,
          total_requests: 20,
          active_days: 5,
          today_tokens: options?.todayTokens ?? 5000,
          last_30_days_tokens: 12000,
          days: [{ date: '2026-12-13', count: options?.todayTokens ?? 5000 }],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (url.startsWith('/api/v1/conversations/conv_1')) {
      return new Response(
        JSON.stringify({
          id: 'conv_1',
          title: 'Architecture Patterns Deep Dive',
          timestamp: '2026-12-01T10:00:00Z',
          messages: [
            {
              id: 'm1',
              role: 'user',
              content: 'Explain CQRS',
              timestamp: '2026-12-01T10:00:00Z',
            },
            {
              id: 'm2',
              role: 'assistant',
              content: 'CQRS separates reads from writes.',
              timestamp: '2026-12-01T10:00:05Z',
            },
          ],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    }
    if (url.startsWith('/api/v1/conversations')) {
      return new Response(JSON.stringify({ items: options?.conversations ?? [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (url.startsWith('/api/v1/conflicts')) {
      return new Response(JSON.stringify({ conflicts: options?.conflicts ?? [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (url.startsWith('/api/v1/dead-reports')) {
      return new Response(JSON.stringify({ items: options?.deadReports ?? [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    return new Response(JSON.stringify({ detail: 'Not found' }), { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('Sidebar', () => {
  beforeEach(() => {
    mockPush.mockReset();
    mockPathname = '/chat';
    useUIStore.setState({ isSidebarExpanded: true, isSearchModalOpen: false });
    useChatStore.getState().resetChat();
    seedAuthenticatedUser();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    useAuthStore.getState().clearAuth();
  });

  it('shows live conversations without Workspace section and zero counts by default when expanded', async () => {
    mockSidebarEndpoints({
      conversations: [
        {
          id: 'conv_1',
          title: 'Architecture Patterns Deep Dive',
          timestamp: '2026-12-01T10:00:00Z',
        },
        {
          id: 'conv_2',
          title: 'PostgreSQL vs Qdrant Vector Setup',
          timestamp: '2026-12-02T10:00:00Z',
        },
      ],
    });

    renderWithQuery(<Sidebar />);

    const aside = screen.getByRole('complementary', { name: 'Navigation sidebar' });
    expect(aside).toHaveAttribute('data-state', 'expanded');
    expect(screen.queryByText('Workspace')).not.toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'New workspace (coming soon)' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Search' })).not.toBeInTheDocument();
    expect(screen.getAllByText('Research Lab').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('All')).toBeInTheDocument();
    expect(await screen.findByText('Architecture Patterns Deep Dive')).toBeInTheDocument();
    expect(screen.getByText('PostgreSQL vs Qdrant Vector Setup')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument();

    // No hardcoded badge count of 3
    expect(screen.queryByText('3')).not.toBeInTheDocument();
  });

  it('reveals the nav scrollbar only during scrolling', async () => {
    mockSidebarEndpoints();
    renderWithQuery(<Sidebar />);
    const nav = screen.getByRole('navigation', { name: 'Primary' });
    expect(nav).toHaveClass('sidebar-scroll-area');
    expect(nav).toHaveAttribute('data-scrolling', 'false');
    fireEvent.scroll(nav);
    expect(nav).toHaveAttribute('data-scrolling', 'true');
    await waitFor(() => expect(nav).toHaveAttribute('data-scrolling', 'false'), {
      timeout: 1500,
    });
  });

  it('displays live conflict and dead-report counts from backend queries', async () => {
    mockSidebarEndpoints({
      conflicts: [
        { conflict_id: 'c1', resolution_status: 'PENDING' },
        { conflict_id: 'c2', resolution_status: 'RESOLVED' },
      ],
      deadReports: [{ id: 'dr1' }, { id: 'dr2' }],
    });

    renderWithQuery(<Sidebar />);

    const triageLink = screen.getByRole('link', { name: 'Dead reports triage' });
    const conflictsLink = screen.getByRole('link', { name: 'Conflicts' });
    expect(await within(triageLink).findByText('2')).toBeInTheDocument();
    expect(within(conflictsLink).getByText('1')).toBeInTheDocument();
  });

  it('collapses to an icon rail that hides secondary sections', async () => {
    mockSidebarEndpoints({
      conversations: [
        {
          id: 'conv_1',
          title: 'Architecture Patterns Deep Dive',
          timestamp: '2026-12-01T10:00:00Z',
        },
      ],
    });
    const user = userEvent.setup();
    renderWithQuery(<Sidebar />);
    await screen.findByText('Architecture Patterns Deep Dive');

    await user.click(screen.getByRole('button', { name: 'Collapse sidebar' }));

    expect(useUIStore.getState().isSidebarExpanded).toBe(false);
    const aside = screen.getByRole('complementary', { name: 'Navigation sidebar' });
    expect(aside).toHaveAttribute('data-state', 'collapsed');
    expect(screen.queryByText('Workspace')).not.toBeInTheDocument();
    expect(screen.queryByText('Architecture Patterns Deep Dive')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Expand sidebar' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Settings' })).not.toBeInTheDocument();

    // Clicking anywhere on the collapsed aside expands it cleanly and restores Collapse sidebar
    await user.click(aside);
    expect(useUIStore.getState().isSidebarExpanded).toBe(true);
    expect(aside).toHaveAttribute('data-state', 'expanded');
    expect(screen.getByRole('button', { name: 'Collapse sidebar' })).toBeInTheDocument();
  });

  it('expands the collapsed rail when clicking anywhere on the sidebar without keeping a Settings button', async () => {
    mockSidebarEndpoints();
    useUIStore.setState({ isSidebarExpanded: false });
    const user = userEvent.setup();
    renderWithQuery(<Sidebar />);

    const aside = screen.getByRole('complementary', { name: 'Navigation sidebar' });
    expect(aside).toHaveAttribute('data-state', 'collapsed');
    expect(screen.queryByRole('button', { name: 'Expand sidebar' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Settings' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Settings' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('link', { name: 'Dead reports triage' }));
    expect(useUIStore.getState().isSidebarExpanded).toBe(true);
    expect(aside).toHaveAttribute('data-state', 'expanded');
  });

  it('omits the Search button in both expanded and collapsed sidebar states', async () => {
    mockSidebarEndpoints();
    renderWithQuery(<Sidebar />);
    expect(screen.queryByRole('button', { name: 'Search' })).not.toBeInTheDocument();
    useUIStore.setState({ isSidebarExpanded: false });
    expect(screen.queryByRole('button', { name: 'Search' })).not.toBeInTheDocument();
  });

  it('filters the live conversation list by title and loads selected conversation via getConversation', async () => {
    mockSidebarEndpoints({
      conversations: [
        {
          id: 'conv_1',
          title: 'Architecture Patterns Deep Dive',
          timestamp: '2026-12-01T10:00:00Z',
        },
        {
          id: 'conv_2',
          title: 'PostgreSQL vs Qdrant Vector Setup',
          timestamp: '2026-12-02T10:00:00Z',
        },
      ],
    });
    const user = userEvent.setup();
    renderWithQuery(<Sidebar />);
    await screen.findByText('Architecture Patterns Deep Dive');

    await user.click(screen.getByRole('button', { name: 'Filter conversations' }));
    await user.type(screen.getByLabelText('Filter conversations by title'), 'postgres');
    expect(screen.getByText('PostgreSQL vs Qdrant Vector Setup')).toBeInTheDocument();
    expect(screen.queryByText('Architecture Patterns Deep Dive')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Clear filter' }));
    await user.click(screen.getByRole('button', { name: 'Architecture Patterns Deep Dive' }));

    await waitFor(() => {
      expect(useChatStore.getState().conversationId).toBe('conv_1');
      expect(useChatStore.getState().messages).toHaveLength(2);
      expect(mockPush).toHaveBeenCalledWith('/chat/conv_1');
    });
  });

  it('shows honest empty state when no conversations exist', async () => {
    mockSidebarEndpoints({ conversations: [] });
    renderWithQuery(<Sidebar />);
    expect(await screen.findByText('No conversations yet.')).toBeInTheDocument();
  });

  it('exposes prefetched Link hrefs for chat, triage, and conflicts and keeps Settings out of Sidebar', async () => {
    mockPathname = '/triage';
    mockSidebarEndpoints();
    renderWithQuery(<Sidebar />);
    await screen.findByText('No conversations yet.');

    expect(screen.getByRole('link', { name: 'New chat' })).toHaveAttribute('href', '/chat');
    expect(screen.getByRole('link', { name: 'Dead reports triage' })).toHaveAttribute(
      'href',
      '/triage',
    );
    expect(screen.getByRole('link', { name: 'Dead reports triage' })).toHaveAttribute(
      'aria-current',
      'page',
    );
    expect(screen.getByRole('link', { name: 'Conflicts' })).toHaveAttribute('href', '/conflicts');
    expect(screen.queryByRole('button', { name: 'Settings' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Settings' })).not.toBeInTheDocument();
  });

  it('renders Usage Gauge submenu above UserAvatar in footer and opens 5-hour & Weekly limits without expanding collapsed rail', async () => {
    mockSidebarEndpoints({ todayTokens: 5000 });
    useUIStore.setState({ isSidebarExpanded: false });
    const user = userEvent.setup();
    renderWithQuery(<Sidebar />);

    const aside = screen.getByRole('complementary', { name: 'Navigation sidebar' });
    const usageButton = screen.getByRole('button', { name: /Usage limits, \d+% used this week/ });
    const avatarButton = screen.getByRole('button', { name: 'User profile menu' });

    // Usage button appears above UserAvatar in DOM order
    expect(
      usageButton.compareDocumentPosition(avatarButton) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(usageButton.querySelector('[data-slot="gauge"] svg')).not.toBeNull();
    await waitFor(() => {
      expect(usageButton).toHaveAccessibleName('Usage limits, 1% used this week');
      expect(usageButton.querySelector('[data-slot="gauge"]')).toHaveTextContent('1');
      expect(usageButton.querySelector('[data-slot="gauge"]')?.textContent).not.toContain('%');
    });

    await user.click(usageButton);

    // Submenu opens with 5-hour limit and Weekly limit without expanding collapsed rail
    expect(aside).toHaveAttribute('data-state', 'collapsed');
    expect(useUIStore.getState().isSidebarExpanded).toBe(false);
    expect(await screen.findByText('5-hour limit')).toBeInTheDocument();
    expect(screen.getByText('Weekly limit')).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /view full usage & heatmap/i })).toHaveAttribute(
      'href',
      '/profile',
    );
  });

  it('renders bigger/curvier sidebar icons with stroke-width >= 2 and 22px sizing', async () => {
    mockSidebarEndpoints();
    renderWithQuery(<Sidebar />);
    await screen.findByText('No conversations yet.');

    const collapseBtnSvg = screen
      .getByRole('button', { name: 'Collapse sidebar' })
      .querySelector('svg');
    const newChatSvg = screen.getByRole('link', { name: 'New chat' }).querySelector('svg');
    const triageSvg = screen
      .getByRole('link', { name: 'Dead reports triage' })
      .querySelector('svg');
    const conflictsSvg = screen.getByRole('link', { name: 'Conflicts' }).querySelector('svg');

    for (const svg of [collapseBtnSvg, newChatSvg, triageSvg, conflictsSvg]) {
      expect(svg).not.toBeNull();
      expect(svg).toHaveClass('w-[22px]', 'h-[22px]');
      const strokeWidth = Number(svg?.getAttribute('stroke-width'));
      expect(strokeWidth).toBeGreaterThanOrEqual(2);
    }
  });
});
