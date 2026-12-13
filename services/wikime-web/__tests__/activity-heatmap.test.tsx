import React from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ActivityHeatmap, type ActivityDay } from '@/components/ui/activity-heatmap';
import { ProfileView } from '@/components/profile/ProfileView';
import { useAuthStore } from '@/stores/authStore';

const { mockFetchTokenUsage } = vi.hoisted(() => ({
  mockFetchTokenUsage: vi.fn(),
}));

vi.mock('@/lib/apiClient', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/apiClient')>();
  return {
    ...actual,
    fetchTokenUsage: mockFetchTokenUsage,
  };
});

const SAMPLE_DAYS: ActivityDay[] = [
  { date: '2026-01-04', count: 0, prompt_tokens: 0, completion_tokens: 0, request_count: 0 },
  { date: '2026-01-05', count: 120, prompt_tokens: 80, completion_tokens: 40, request_count: 1 },
  { date: '2026-01-06', count: 480, prompt_tokens: 300, completion_tokens: 180, request_count: 2 },
  { date: '2026-01-07', count: 1200, prompt_tokens: 800, completion_tokens: 400, request_count: 4 },
  {
    date: '2026-01-08',
    count: 3400,
    prompt_tokens: 2200,
    completion_tokens: 1200,
    request_count: 9,
  },
];

function createMatchMedia(reducedMotion: boolean) {
  return (query: string): MediaQueryList => ({
    matches: query === '(prefers-reduced-motion: reduce)' ? reducedMotion : false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  });
}

describe('ActivityHeatmap', () => {
  const originalMatchMedia = window.matchMedia;

  beforeEach(() => {
    window.matchMedia = createMatchMedia(false);
  });

  afterEach(() => {
    window.matchMedia = originalMatchMedia;
    vi.clearAllMocks();
  });

  it('assigns green intensity data-level 0..4 across activity counts', () => {
    const { container } = render(
      <ActivityHeatmap
        days={SAMPLE_DAYS}
        label="AI chat tokens spent"
        unit={{ one: 'token', other: 'tokens' }}
      />,
    );

    const cells = Array.from(container.querySelectorAll<HTMLButtonElement>('[role="gridcell"]'));
    expect(cells).toHaveLength(5);

    const byDate = new Map(cells.map((cell) => [cell.dataset.date, cell]));
    expect(byDate.get('2026-01-04')).toHaveAttribute('data-level', '0');
    expect(byDate.get('2026-01-05')).toHaveAttribute('data-level', '1');
    expect(byDate.get('2026-01-06')).toHaveAttribute('data-level', '2');
    expect(byDate.get('2026-01-07')).toHaveAttribute('data-level', '3');
    expect(byDate.get('2026-01-08')).toHaveAttribute('data-level', '4');
  });

  it('honors explicit thresholds for level computation', () => {
    const { container } = render(
      <ActivityHeatmap
        days={[
          { date: '2026-01-05', count: 5 },
          { date: '2026-01-06', count: 10 },
          { date: '2026-01-07', count: 50 },
          { date: '2026-01-08', count: 100 },
          { date: '2026-01-09', count: 500 },
        ]}
        thresholds={[10, 50, 100, 500]}
      />,
    );

    const byDate = new Map(
      Array.from(container.querySelectorAll<HTMLButtonElement>('[role="gridcell"]')).map((cell) => [
        cell.dataset.date,
        cell,
      ]),
    );

    expect(byDate.get('2026-01-05')).toHaveAttribute('data-level', '0');
    expect(byDate.get('2026-01-06')).toHaveAttribute('data-level', '1');
    expect(byDate.get('2026-01-07')).toHaveAttribute('data-level', '2');
    expect(byDate.get('2026-01-08')).toHaveAttribute('data-level', '3');
    expect(byDate.get('2026-01-09')).toHaveAttribute('data-level', '4');
  });

  it('displays the total token summary and accessible live text', () => {
    render(
      <ActivityHeatmap
        days={SAMPLE_DAYS}
        label="AI chat tokens spent"
        period="Last 90 days"
        unit={{ one: 'token', other: 'tokens' }}
      />,
    );

    expect(screen.getByText('5,200')).toBeInTheDocument();
    expect(screen.getByText('tokens · AI chat tokens spent')).toBeInTheDocument();
    expect(screen.getByText('Last 90 days')).toBeInTheDocument();
    expect(
      screen.getByText('5,200 tokens — AI chat tokens spent (Last 90 days)'),
    ).toBeInTheDocument();
  });

  it('supports keyboard Arrow, Home/End, Enter/Space selection, and Escape', async () => {
    const user = userEvent.setup();
    const onSelectDate = vi.fn();

    const { container } = render(
      <ActivityHeatmap
        days={SAMPLE_DAYS}
        label="AI chat tokens spent"
        unit={{ one: 'token', other: 'tokens' }}
        onSelectDate={onSelectDate}
      />,
    );

    const jan4 = container.querySelector<HTMLButtonElement>('[data-date="2026-01-04"]');
    const jan5 = container.querySelector<HTMLButtonElement>('[data-date="2026-01-05"]');
    const jan8 = container.querySelector<HTMLButtonElement>('[data-date="2026-01-08"]');
    expect(jan4).not.toBeNull();
    expect(jan5).not.toBeNull();
    expect(jan8).not.toBeNull();

    act(() => {
      jan4!.focus();
    });
    expect(jan4).toHaveFocus();

    await user.keyboard('{ArrowDown}');
    expect(jan5).toHaveFocus();

    await user.keyboard('{End}');
    expect(jan5).toHaveFocus();

    await user.keyboard('{Control>}{End}{/Control}');
    expect(jan8).toHaveFocus();

    await user.keyboard('{Control>}{Home}{/Control}');
    expect(jan4).toHaveFocus();

    await user.keyboard('{ArrowDown}');
    expect(jan5).toHaveFocus();

    await user.keyboard('{Enter}');
    expect(onSelectDate).toHaveBeenLastCalledWith('2026-01-05', SAMPLE_DAYS[1]);
    expect(jan5).toHaveAttribute('aria-selected', 'true');

    await user.keyboard('{Escape}');
    expect(onSelectDate).toHaveBeenLastCalledWith(null, null);
    expect(jan5).toHaveAttribute('aria-selected', 'false');
  });

  it('pins and unpins highlight level via legend swatches', async () => {
    const user = userEvent.setup();
    const { container } = render(<ActivityHeatmap days={SAMPLE_DAYS} />);

    const grid = container.querySelector('[role="grid"]');
    const swatch3 = screen.getByRole('button', { name: 'Highlight activity level 3' });

    expect(grid).not.toHaveAttribute('data-highlight');
    expect(swatch3).toHaveAttribute('aria-pressed', 'false');

    await user.click(swatch3);
    expect(swatch3).toHaveAttribute('aria-pressed', 'true');
    expect(grid).toHaveAttribute('data-highlight', '3');

    await user.click(swatch3);
    expect(swatch3).toHaveAttribute('aria-pressed', 'false');
    expect(grid).not.toHaveAttribute('data-highlight');
  });

  it('respects prefers-reduced-motion without crashing or setting data-revealed', () => {
    window.matchMedia = createMatchMedia(true);

    const { container } = render(
      <ActivityHeatmap
        days={SAMPLE_DAYS}
        label="AI chat tokens spent"
        unit={{ one: 'token', other: 'tokens' }}
      />,
    );

    const grid = container.querySelector('[role="grid"]');
    expect(grid).not.toHaveAttribute('data-revealed');
    expect(screen.getByText('5,200')).toBeInTheDocument();
    expect(screen.getByText('tokens · AI chat tokens spent')).toBeInTheDocument();

    const firstCell = container.querySelector<HTMLButtonElement>('[data-date="2026-01-04"]');
    expect(firstCell).toBeVisible();
    fireEvent.mouseEnter(firstCell!);
    expect(screen.getByRole('tooltip')).toHaveTextContent('0 tokens');
  });
});

describe('ProfileView', () => {
  const originalMatchMedia = window.matchMedia;

  beforeEach(() => {
    window.matchMedia = createMatchMedia(true);
    useAuthStore.setState({
      isAuthenticated: true,
      displayName: 'Ada Lovelace',
      email: 'ada@wikime.dev',
      workspaceId: 'ws_1',
      workspaceName: 'Research',
      role: 'owner',
    });
  });

  afterEach(() => {
    window.matchMedia = originalMatchMedia;
    vi.clearAllMocks();
  });

  it('renders identity header, summary cards, heatmap, and day detail strip', async () => {
    mockFetchTokenUsage.mockResolvedValue({
      period_days: 365,
      start_date: '2026-01-04',
      end_date: '2026-01-08',
      total_tokens: 5200,
      prompt_tokens: 3380,
      completion_tokens: 1820,
      total_requests: 16,
      active_days: 4,
      today_tokens: 3400,
      last_30_days_tokens: 5200,
      days: SAMPLE_DAYS,
    });

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const user = userEvent.setup();

    const { container } = render(
      <QueryClientProvider client={queryClient}>
        <ProfileView />
      </QueryClientProvider>,
    );

    expect(screen.getByRole('heading', { name: 'Ada Lovelace' })).toBeInTheDocument();
    expect(screen.getByText('AL')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /open settings/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/open settings/i)).not.toBeInTheDocument();

    await waitFor(() => {
      expect(mockFetchTokenUsage).toHaveBeenCalledWith(365, expect.any(AbortSignal));
      expect(screen.getByText('tokens · AI chat tokens spent')).toBeInTheDocument();
    });

    // Both 5-hour limit and Weekly limit RateLimitMeter cards render with derived remaining counts
    const meters = container.querySelectorAll('[data-slot="rate-limit-meter"]');
    expect(meters).toHaveLength(2);
    expect(screen.getByText('5-hour limit')).toBeInTheDocument();
    expect(screen.getByText('Weekly limit')).toBeInTheDocument();

    const fiveHourBar = screen.getByRole('meter', { name: '5-hour limit' });
    expect(fiveHourBar).toHaveAttribute('aria-valuemin', '0');
    expect(fiveHourBar).toHaveAttribute('aria-valuemax', '50000');
    expect(fiveHourBar).toHaveAttribute('aria-valuenow', '46600');

    const weeklyBar = screen.getByRole('meter', { name: 'Weekly limit' });
    expect(weeklyBar).toHaveAttribute('aria-valuemin', '0');
    expect(weeklyBar).toHaveAttribute('aria-valuemax', '500000');
    expect(weeklyBar).toHaveAttribute('aria-valuenow', '494800');

    await waitFor(() => {
      expect(screen.getByText('46,600')).toBeInTheDocument();
      expect(screen.getByText('494,800')).toBeInTheDocument();
    });

    expect(screen.getByText('3,400')).toBeInTheDocument();
    expect(screen.getByText('16 requests')).toBeInTheDocument();

    const dayButton = screen.getByRole('gridcell', { name: /1,200 tokens on/i });
    await user.click(dayButton);

    expect(screen.getByText('2026-01-07')).toBeInTheDocument();
    expect(screen.getByText('800')).toBeInTheDocument();
    expect(screen.getByText('400')).toBeInTheDocument();

    const btn90d = screen.getByRole('button', { name: '90d' });
    await user.click(btn90d);

    await waitFor(() => {
      expect(mockFetchTokenUsage).toHaveBeenCalledWith(90, expect.any(AbortSignal));
    });
  });

  it('renders accessible error alert and retries on click', async () => {
    mockFetchTokenUsage
      .mockRejectedValueOnce(new Error('Usage service unavailable'))
      .mockResolvedValueOnce({
        period_days: 365,
        start_date: '2026-01-04',
        end_date: '2026-01-08',
        total_tokens: 5200,
        prompt_tokens: 3380,
        completion_tokens: 1820,
        total_requests: 16,
        active_days: 4,
        today_tokens: 3400,
        last_30_days_tokens: 5200,
        days: SAMPLE_DAYS,
      });

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const user = userEvent.setup();

    render(
      <QueryClientProvider client={queryClient}>
        <ProfileView />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Usage service unavailable');
    });

    await user.click(screen.getByRole('button', { name: /retry/i }));

    await waitFor(() => {
      expect(screen.getByText('tokens · AI chat tokens spent')).toBeInTheDocument();
    });
  });
});
