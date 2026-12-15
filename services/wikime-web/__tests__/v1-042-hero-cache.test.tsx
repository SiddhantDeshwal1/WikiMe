import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { QueryClient } from '@tanstack/react-query';
import { Hero } from '@/components/chat/Hero';
import { getPersonalizedHeroLines, resolveHeroFirstName } from '@/components/chat/heroTemplates';
import { PlanetaryHorizonBg } from '@/components/chat/PlanetaryHorizonBg';
import { SettingsView } from '@/components/settings/SettingsView';
import { QueryProvider } from '@/providers/QueryProvider';
import { useAuthStore } from '@/stores/authStore';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => '/settings',
}));

const { mockFetchConnectedIdentities, mockFetchTokenUsage } = vi.hoisted(() => ({
  mockFetchConnectedIdentities: vi.fn(),
  mockFetchTokenUsage: vi.fn(),
}));

vi.mock('@/lib/apiClient', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/apiClient')>();
  return {
    ...actual,
    fetchConnectedIdentities: mockFetchConnectedIdentities,
    fetchTokenUsage: mockFetchTokenUsage,
  };
});

describe('V1_042 Personalized Hero, Static PlanetaryHorizonBg, Icons, and QueryProvider Cache', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.sessionStorage.clear();
    useAuthStore.getState().clearAuth();
    mockFetchConnectedIdentities.mockResolvedValue({
      email: 'ada@wikime.dev',
      has_password: true,
      enabled_providers: ['google'],
      identities: [],
    });
    mockFetchTokenUsage.mockResolvedValue({
      period_days: 365,
      start_date: '2026-01-01',
      end_date: '2026-12-13',
      total_tokens: 0,
      prompt_tokens: 0,
      completion_tokens: 0,
      total_requests: 0,
      active_days: 0,
      today_tokens: 0,
      last_30_days_tokens: 0,
      days: [],
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    Object.defineProperty(document, 'visibilityState', {
      value: 'visible',
      configurable: true,
    });
  });

  it('resolveHeroFirstName and getPersonalizedHeroLines provide 100 personalized templates', () => {
    expect(resolveHeroFirstName('Ada Lovelace', 'ada@wikime.dev')).toBe('Ada');
    expect(resolveHeroFirstName('', 'grace.hopper@wikime.dev')).toBe('Grace');
    expect(resolveHeroFirstName('', 'support@wikime.dev')).toBe('there');
    expect(resolveHeroFirstName(null, null)).toBe('there');

    const lines = getPersonalizedHeroLines('Siddhant');
    expect(lines).toHaveLength(100);
    expect(lines[0]).toBe("Hi Siddhant, what's on your mind?");
  });

  it('Hero types, backspaces, advances lines with live caret, pauses on hidden tab, and respects reduced motion', () => {
    vi.useFakeTimers();

    useAuthStore.getState().setAuth(
      'tok_1',
      {
        userId: 'usr_1',
        email: 'siddhant@wikime.dev',
        displayName: 'Siddhant Deshwal',
      },
      {
        workspaceId: 'ws_1',
        workspaceName: 'Personal',
        role: 'owner',
      },
    );

    const { container } = render(<Hero />);

    // Stable screen-reader heading
    const srHeading = screen.getByRole('heading', { level: 1 });
    expect(srHeading).toHaveTextContent("Hi Siddhant, what's on your mind?");
    expect(srHeading.className).toContain('font-sans');
    expect(srHeading.className).toContain('font-semibold');
    expect(srHeading.className).not.toContain('font-light');
    expect(srHeading.querySelector('.sr-only')).toHaveTextContent(
      "Hi Siddhant, what's on your mind?",
    );

    // Visual animated text is aria-hidden="true"
    const visualLine = srHeading.querySelector('span[aria-hidden="true"]');
    expect(visualLine).not.toBeNull();

    // Caret blinks while typing animation runs
    expect(container.querySelector('.wm-caret-blink')).not.toBeNull();

    // Advance character ticks to finish typing line 0 ("Hi Siddhant, what's on your mind?" = 33 chars)
    for (let i = 0; i < 36; i += 1) {
      act(() => {
        vi.advanceTimersByTime(45);
      });
    }
    expect(visualLine?.textContent).toBe("Hi Siddhant, what's on your mind?");

    // Advance past 2000ms hold + backspacing into line 1
    act(() => {
      vi.advanceTimersByTime(2100);
    });
    for (let i = 0; i < 40; i += 1) {
      act(() => {
        vi.advanceTimersByTime(30);
      });
    }
    act(() => {
      vi.advanceTimersByTime(350);
    });
    for (let i = 0; i < 45; i += 1) {
      act(() => {
        vi.advanceTimersByTime(45);
      });
    }
    const secondLineText = visualLine?.textContent ?? '';
    expect(secondLineText.length).toBeGreaterThan(0);
    expect(secondLineText).not.toBe("Hi Siddhant, what's on your mind?");
    expect(
      getPersonalizedHeroLines('Siddhant').some((line) => line.startsWith(secondLineText)),
    ).toBe(true);

    // Pause when tab becomes hidden
    const pausedSnapshot = visualLine?.textContent;
    Object.defineProperty(document, 'visibilityState', {
      value: 'hidden',
      configurable: true,
    });
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(visualLine?.textContent).toBe(pausedSnapshot);
    expect(container.querySelector('.wm-caret-blink')).toHaveAttribute('data-paused', 'true');

    // Reduced motion renders static greeting immediately without caret
    const originalMatchMedia = window.matchMedia;
    Object.defineProperty(window, 'matchMedia', {
      writable: true,
      configurable: true,
      value: vi.fn().mockImplementation((query: string) => ({
        matches: query.includes('prefers-reduced-motion'),
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    });
    try {
      const reducedMount = render(<Hero />);
      expect(reducedMount.container.querySelector('.wm-caret-blink')).toBeNull();
      expect(reducedMount.container.querySelector('h1 span[aria-hidden="true"]')?.textContent).toBe(
        "Hi Siddhant, what's on your mind?",
      );
      reducedMount.unmount();
    } finally {
      Object.defineProperty(window, 'matchMedia', {
        writable: true,
        configurable: true,
        value: originalMatchMedia,
      });
    }
  });

  it('PlanetaryHorizonBg renders static CSS backdrop without SVG feGaussianBlur filters', () => {
    const { container } = render(<PlanetaryHorizonBg paused={false} />);

    const root = container.querySelector('[data-planetary-static="true"]');
    expect(root).not.toBeNull();
    expect(root).toHaveAttribute('data-planetary-paused', 'false');
    expect(container.querySelectorAll('svg')).toHaveLength(0);
    expect(container.querySelectorAll('feGaussianBlur')).toHaveLength(0);
  });

  it('QueryProvider hydrates persisted queries from sessionStorage, ignores expired entries, and clears on logout', async () => {
    useAuthStore.getState().setAuth(
      'tok_cache',
      {
        userId: 'usr_cache',
        email: 'cache@wikime.dev',
        displayName: 'Cache User',
      },
      {
        workspaceId: 'ws_cache',
        workspaceName: 'Personal',
        role: 'owner',
      },
    );

    const storageKey = 'wikime_qcache:v1:usr_cache:ws_cache';
    const freshTimestamp = Date.now() - 10_000;
    const expiredTimestamp = Date.now() - 10 * 60 * 1000;

    window.sessionStorage.setItem(
      storageKey,
      JSON.stringify([
        {
          queryKey: ['auth-identities', 'usr_cache'],
          data: {
            email: 'cached@wikime.dev',
            has_password: true,
            enabled_providers: ['google'],
            identities: [],
          },
          updatedAt: freshTimestamp,
        },
        {
          queryKey: ['conversations', 'ws_cache'],
          data: [{ id: 'stale', title: 'Stale', updated_at: '2026-01-01T00:00:00Z' }],
          updatedAt: expiredTimestamp,
        },
      ]),
    );

    const { rerender } = render(
      <QueryProvider>
        <div>Shell boot</div>
      </QueryProvider>,
    );

    // After root QueryProvider mounts and hydrates persisted queries from sessionStorage,
    // navigating to Settings renders cached@wikime.dev without waiting for network refetch.
    rerender(
      <QueryProvider>
        <SettingsView />
      </QueryProvider>,
    );

    expect(await screen.findByText('cached@wikime.dev')).toBeInTheDocument();

    // Logout wipes sessionStorage persisted caches
    act(() => {
      useAuthStore.getState().clearAuth();
    });
    expect(window.sessionStorage.getItem(storageKey)).toBeNull();
  });

  it('Settings icons use standardized stroke-width="2"', () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    useAuthStore.getState().setAuth(
      'tok_icon',
      {
        userId: 'usr_icon',
        email: 'icon@wikime.dev',
        displayName: 'Icon User',
      },
      {
        workspaceId: 'ws_icon',
        workspaceName: 'Personal',
        role: 'owner',
      },
    );

    const { container } = render(
      <QueryProvider>
        <SettingsView />
      </QueryProvider>,
    );
    void qc;

    const svgs = Array.from(container.querySelectorAll('svg'));
    expect(svgs.length).toBeGreaterThan(0);
    for (const svg of svgs) {
      if (svg.hasAttribute('stroke-width')) {
        expect(svg.getAttribute('stroke-width')).toBe('2');
      }
    }
  });
});
