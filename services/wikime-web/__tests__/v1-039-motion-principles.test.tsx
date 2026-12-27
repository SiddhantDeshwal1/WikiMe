import React, { useRef } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import RootTemplate from '@/app/template';
import DashboardTemplate from '@/app/(dashboard)/template';
import AuthTemplate from '@/app/(auth)/template';
import { PageTransition } from '@/components/motion/PageTransition';
import { CompletionBurst } from '@/components/motion/CompletionBurst';
import { IngestReviewCard } from '@/components/ingest/IngestReviewCard';
import { SignupFlow } from '@/components/auth/SignupFlow';
import { CodeBlock } from '@/components/typography/CodeBlock';
import { HistoryDrawer } from '@/components/panels/HistoryDrawer';
import { LibraryDrawer } from '@/components/panels/LibraryDrawer';
import { SearchModal } from '@/components/panels/SearchModal';
import { TriageDashboard } from '@/components/triage/TriageDashboard';
import { ConflictResolutionDrawer } from '@/components/conflict/ConflictResolutionDrawer';
import { useElasticOverscroll } from '@/hooks/useElasticOverscroll';
import type { ConflictRecordDTO, IngestDraftDTO } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn() }),
  usePathname: () => '/chat',
}));

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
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

function renderWithQuery(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function makeDraft(overrides: Partial<IngestDraftDTO> = {}): IngestDraftDTO {
  return {
    ingest_id: 'ing_motion_1',
    status: 'EXTRACTING',
    review_revision: 1,
    title: 'Motion Test Draft',
    summary: 'Draft summary',
    topics: [],
    entities: [],
    claims: [],
    sources: [],
    extracted_text_preview: null,
    warnings: [],
    conflicts: [],
    failure: null,
    created_at: '2026-12-12T08:00:00Z',
    updated_at: '2026-12-12T08:01:00Z',
    ...overrides,
  };
}

function seedAuthenticated() {
  useAuthStore.getState().setSession({
    access_token: 'tok',
    token_type: 'bearer',
    expires_in: 900,
    user: { id: 'u1', email: 'u1@wikime.dev', display_name: 'User One' },
    workspace: { id: 'w1', org_id: 'o1', name: 'Personal', role: 'owner' },
  });
}

beforeEach(() => {
  useIngestStore.getState().resetIngests();
  useUIStore.setState({
    isHistoryDrawerOpen: false,
    isLibraryDrawerOpen: false,
    isSearchModalOpen: false,
  });
  seedAuthenticated();
  vi.stubGlobal('fetch', vi.fn());
});

afterEach(() => {
  useIngestStore.getState().resetIngests();
  useUIStore.setState({
    isHistoryDrawerOpen: false,
    isLibraryDrawerOpen: false,
    isSearchModalOpen: false,
  });
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('V1_039 Phase 3 — Motion Principles', () => {
  it('renders .wm-page-enter across PageTransition and root/dashboard/auth templates', () => {
    const { container: c1 } = render(
      <PageTransition className="custom-class">
        <span>Page content</span>
      </PageTransition>,
    );
    const el1 = c1.firstElementChild as HTMLElement;
    expect(el1).toHaveClass('wm-page-enter', 'custom-class');

    const { container: c2 } = render(
      <RootTemplate>
        <div>Root</div>
      </RootTemplate>,
    );
    expect(c2.firstElementChild).toHaveClass('wm-page-enter', 'min-h-[100dvh]', 'w-full');

    const { container: c3 } = render(
      <DashboardTemplate>
        <div>Dashboard</div>
      </DashboardTemplate>,
    );
    expect(c3.firstElementChild).toHaveClass('h-full', 'w-full');
    expect(c3.firstElementChild).not.toHaveClass('wm-page-enter');

    const { container: c4 } = render(
      <AuthTemplate>
        <div>Auth</div>
      </AuthTemplate>,
    );
    expect(c4.firstElementChild).toHaveClass('wm-page-enter', 'w-full');
  });

  it('renders ThoughtChain step progression and CompletionBurst on INDEXED', async () => {
    const extractingDraft = makeDraft({ status: 'EXTRACTING' });
    const { rerender, container } = renderWithQuery(<IngestReviewCard draft={extractingDraft} />);

    const chain = screen.getByLabelText('Upload progress');
    expect(
      within(chain).getByText('Parsing').closest('[data-slot="thought-chain-step"]'),
    ).toHaveAttribute('data-status', 'active');
    expect(
      within(chain).getByText('Review').closest('[data-slot="thought-chain-step"]'),
    ).toHaveAttribute('data-status', 'pending');
    expect(container.querySelectorAll('.wm-particle-dot')).toHaveLength(0);

    const indexedDraft = makeDraft({
      status: 'INDEXED',
      updated_at: '2026-12-12T08:02:00Z',
    });
    rerender(
      <QueryClientProvider
        client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
      >
        <IngestReviewCard draft={indexedDraft} />
      </QueryClientProvider>,
    );

    await waitFor(() => {
      const updatedChain = screen.getByLabelText('Upload progress');
      expect(
        within(updatedChain).getByText('Parsing').closest('[data-slot="thought-chain-step"]'),
      ).toHaveAttribute('data-status', 'done');
      expect(
        within(updatedChain).getByText('Review').closest('[data-slot="thought-chain-step"]'),
      ).toHaveAttribute('data-status', 'done');
    });
    expect(
      screen.getByText('Done — saved to memory and available for questions'),
    ).toBeInTheDocument();
    expect(container.querySelectorAll('.wm-particle-dot')).toHaveLength(8);
  });

  it('updates SignupFlow password requirement indicator live as user types', async () => {
    const user = userEvent.setup();
    vi.mocked(global.fetch).mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/v1/auth/capabilities') {
        return new Response(
          JSON.stringify({
            email_signup: { enabled: true },
            oauth: { google: { enabled: false }, github: { enabled: false } },
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response('{}', { status: 200 });
    });

    render(<SignupFlow />);
    await waitFor(() =>
      expect(screen.getByRole('button', { name: /create account/i })).toBeEnabled(),
    );

    const requirement = screen.getByTestId('password-requirement-length');
    expect(requirement).toHaveAttribute('data-met', 'false');
    expect(requirement).toHaveTextContent('At least 8 characters');

    const passwordInput = screen.getByLabelText(/^password$/i);
    await user.type(passwordInput, '1234567');
    expect(requirement).toHaveAttribute('data-met', 'false');

    await user.type(passwordInput, '8');
    expect(requirement).toHaveAttribute('data-met', 'true');

    await user.type(passwordInput, '{Backspace}');
    expect(requirement).toHaveAttribute('data-met', 'false');
  });

  it('renders 8 particle dots in CompletionBurst when active and triggers burst on CodeBlock copy', async () => {
    const user = userEvent.setup();
    const { container, rerender } = render(<CompletionBurst active={false} />);
    expect(container.querySelectorAll('.wm-particle-dot')).toHaveLength(0);

    rerender(<CompletionBurst active />);
    const burst = screen.getByTestId('completion-burst');
    expect(burst).toHaveAttribute('aria-hidden', 'true');
    expect(burst).toHaveClass('pointer-events-none', 'motion-reduce:hidden');
    expect(container.querySelectorAll('.wm-particle-dot')).toHaveLength(8);

    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    });

    const { container: codeContainer } = render(<CodeBlock language="ts" code="const x = 1;" />);
    expect(codeContainer.querySelectorAll('.wm-particle-dot')).toHaveLength(0);

    await user.click(screen.getByRole('button', { name: /copy code to clipboard/i }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith('const x = 1;');
      expect(codeContainer.querySelectorAll('.wm-particle-dot')).toHaveLength(8);
    });
  });

  it('applies damped elastic overscroll at boundaries, springs back, and respects reduced motion', () => {
    vi.useFakeTimers();

    function OverscrollHarness() {
      const ref = useRef<HTMLDivElement>(null);
      useElasticOverscroll(ref);
      return (
        <div ref={ref} data-testid="scroll-box" style={{ overflowY: 'auto', height: '200px' }}>
          <div>Content</div>
        </div>
      );
    }

    // Normal motion
    vi.stubGlobal(
      'matchMedia',
      vi.fn().mockImplementation((query: string) => ({
        matches: false,
        media: query,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
    );

    const { unmount } = render(<OverscrollHarness />);
    const box = screen.getByTestId('scroll-box');
    Object.defineProperty(box, 'scrollTop', { configurable: true, value: 0 });
    Object.defineProperty(box, 'clientHeight', { configurable: true, value: 200 });
    Object.defineProperty(box, 'scrollHeight', { configurable: true, value: 400 });

    act(() => {
      fireEvent.wheel(box, { deltaY: -120 });
    });
    expect(box.style.transform).toMatch(/^translate3d\(0, [0-9.]+px, 0\)$/);
    const match = box.style.transform.match(/translate3d\(0, ([0-9.-]+)px, 0\)/);
    expect(Number(match?.[1])).toBeGreaterThan(0);
    expect(Number(match?.[1])).toBeLessThanOrEqual(18);

    act(() => {
      vi.advanceTimersByTime(150);
    });
    expect(box.style.transition).toBe('transform 280ms cubic-bezier(0.22, 1, 0.36, 1)');
    expect(box.style.transform).toBe('translate3d(0, 0px, 0)');

    unmount();

    // Reduced motion -> no-op
    vi.stubGlobal(
      'matchMedia',
      vi.fn().mockImplementation((query: string) => ({
        matches: query === '(prefers-reduced-motion: reduce)',
        media: query,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      })),
    );

    render(<OverscrollHarness />);
    const reducedBox = screen.getByTestId('scroll-box');
    Object.defineProperty(reducedBox, 'scrollTop', { configurable: true, value: 0 });
    Object.defineProperty(reducedBox, 'clientHeight', { configurable: true, value: 200 });
    Object.defineProperty(reducedBox, 'scrollHeight', { configurable: true, value: 400 });

    act(() => {
      fireEvent.wheel(reducedBox, { deltaY: -120 });
    });
    expect(reducedBox.style.transform).toBe('');
  });

  it('adds .wm-empty-enter to empty states across drawers, search, triage, and conflicts, plus burst on conflict resolve', async () => {
    const user = userEvent.setup();
    vi.mocked(global.fetch).mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url.includes('/api/v1/conversations')) {
        return new Response(JSON.stringify({ conversations: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/api/v1/memories')) {
        return new Response(JSON.stringify({ items: [], total: 0 }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/api/v1/triage/dead-reports')) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/api/v1/ingest')) {
        return new Response(JSON.stringify({ items: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/api/v1/conflicts/conf_1/resolve')) {
        return new Response(JSON.stringify({ conflict_id: 'conf_1', status: 'RESOLVED' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('{}', { status: 200 });
    });

    // 1. HistoryDrawer empty state
    useUIStore.setState({ isHistoryDrawerOpen: true });
    renderWithQuery(<HistoryDrawer />);
    const historyEmpty = await screen.findByText('No conversations yet.');
    expect(historyEmpty.closest('.wm-empty-enter')).not.toBeNull();
    useUIStore.setState({ isHistoryDrawerOpen: false });

    // 2. LibraryDrawer empty state
    useUIStore.setState({ isLibraryDrawerOpen: true });
    renderWithQuery(<LibraryDrawer />);
    const libraryEmpty = await screen.findByText('No saved memories yet.');
    expect(libraryEmpty.closest('.wm-empty-enter')).not.toBeNull();
    useUIStore.setState({ isLibraryDrawerOpen: false });

    // 3. SearchModal empty state
    useUIStore.setState({ isSearchModalOpen: true });
    renderWithQuery(<SearchModal />);
    const searchEmpty = await screen.findByText('Search your saved knowledge');
    expect(searchEmpty.closest('.wm-empty-enter')).not.toBeNull();
    useUIStore.setState({ isSearchModalOpen: false });

    // 4. TriageDashboard empty state
    renderWithQuery(<TriageDashboard />);
    const triageEmpty = await screen.findByText('No failed ingestions.');
    expect(triageEmpty.closest('.wm-empty-enter')).not.toBeNull();

    // 5. ConflictResolutionDrawer empty state & CompletionBurst on resolve
    const { container: emptyConflictContainer } = renderWithQuery(
      <ConflictResolutionDrawer conflicts={[]} />,
    );
    expect(emptyConflictContainer.querySelector('.wm-empty-enter')).toHaveTextContent(
      'No pending knowledge conflicts',
    );

    const pendingConflict: ConflictRecordDTO = {
      conflict_id: 'conf_1',
      existing_item_id: 'item_1',
      existing_title: 'Existing Note',
      match_kind: 'HIGH_SIMILARITY',
      similarity_score: 0.92,
      requires_resolution: true,
      resolution_status: 'PENDING',
    };
    const { container: activeConflictContainer } = renderWithQuery(
      <ConflictResolutionDrawer conflicts={[pendingConflict]} />,
    );
    await user.click(screen.getByRole('button', { name: /keep both/i }));
    await waitFor(() => {
      expect(activeConflictContainer.querySelectorAll('.wm-particle-dot')).toHaveLength(8);
    });
  });
});
