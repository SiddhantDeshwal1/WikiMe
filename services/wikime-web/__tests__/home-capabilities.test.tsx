import React from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LoginForm } from '@/components/auth/LoginForm';
import { SignupFlow } from '@/components/auth/SignupFlow';
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons';
import { LandingPage } from '@/components/home/LandingPage';
import { scrollToHomeSection } from '@/components/home/homeConfig';
import type { AuthCapabilitiesDTO } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';

const mockReplace = vi.fn();
const mockPush = vi.fn();

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: mockReplace,
    push: mockPush,
  }),
  usePathname: () => '/',
}));

function resetAuthStore() {
  useAuthStore.setState({
    accessToken: null,
    userId: null,
    email: null,
    displayName: null,
    workspaceId: null,
    workspaceName: null,
    orgId: null,
    role: null,
    isAuthenticated: false,
    isBootstrapping: false,
    authChecked: false,
  });
}

function seedAuthenticatedStore() {
  useAuthStore.getState().setSession({
    access_token: 'active.jwt.token',
    token_type: 'bearer',
    expires_in: 900,
    user: {
      id: 'usr_1',
      email: 'owner@wikime.dev',
      display_name: 'WikiMe Owner',
    },
    workspace: {
      id: 'ws_1',
      org_id: 'org_1',
      name: 'Research Lab',
      role: 'owner',
    },
  });
}

function mockCapabilitiesFetch(capabilities: AuthCapabilitiesDTO, status = 200) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input.toString();
    if (url === '/api/v1/auth/capabilities') {
      return new Response(JSON.stringify(capabilities), {
        status,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    return new Response(JSON.stringify({ detail: `Unexpected call to ${url}` }), {
      status: 500,
      headers: { 'Content-Type': 'application/json' },
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function setReducedMotion(matches: boolean) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: (query: string): MediaQueryList => ({
      matches: query === '(prefers-reduced-motion: reduce)' ? matches : false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  });
}

describe('LandingPage', () => {
  beforeEach(() => {
    resetAuthStore();
    setReducedMotion(false);
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    window.history.replaceState(null, '', '/');
  });

  it('renders streamlined header, hero, gallery, workflow strip, and pricing without pause buttons or removed CTAs', () => {
    const { container } = render(<LandingPage />);

    expect(
      screen.getByRole('heading', {
        level: 1,
        name: /your second brain,\s*ready when you are\./i,
      }),
    ).toBeInTheDocument();

    // Capsule nav items & single Try WikiMe pill on header right
    const header = screen.getByRole('banner');
    expect(within(header).getByRole('link', { name: 'Features' })).toHaveAttribute(
      'href',
      '#features',
    );
    expect(within(header).getByRole('link', { name: 'How it works' })).toHaveAttribute(
      'href',
      '#how-it-works',
    );
    expect(within(header).getByRole('link', { name: 'Sources' })).toHaveAttribute(
      'href',
      '#sources',
    );
    expect(within(header).getByRole('link', { name: 'Pricing' })).toHaveAttribute(
      'href',
      '#pricing',
    );

    const tryWikiMeLink = within(header).getByRole('link', { name: 'Try WikiMe' });
    expect(tryWikiMeLink).toHaveAttribute('href', '/login');
    expect(within(header).queryByRole('link', { name: /sign in/i })).not.toBeInTheDocument();
    expect(within(header).queryByRole('link', { name: /open wikime/i })).not.toBeInTheDocument();

    // Top OrbitHero CTAs removed
    const featuresSection = container.querySelector('#features')!;
    expect(
      within(featuresSection as HTMLElement).queryByRole('link', { name: /get started/i }),
    ).not.toBeInTheDocument();
    expect(
      within(featuresSection as HTMLElement).queryByRole('link', { name: /see how it works/i }),
    ).not.toBeInTheDocument();

    // Pricing bottom CTA removed
    const pricingSection = container.querySelector('#pricing')!;
    expect(
      within(pricingSection as HTMLElement).queryByRole('link', {
        name: /get started with wikime/i,
      }),
    ).not.toBeInTheDocument();

    // Zero Pause motion / Resume motion buttons anywhere
    expect(screen.queryByRole('button', { name: /pause motion/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /resume motion/i })).not.toBeInTheDocument();

    expect(screen.getByRole('link', { name: 'Start your knowledge library' })).toHaveAttribute(
      'href',
      '/signup',
    );

    // Workflow stages
    expect(screen.getByRole('heading', { level: 3, name: 'Capture' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 3, name: 'Review' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 3, name: 'Recall' })).toBeInTheDocument();

    // Illustrative workspace previews disclosure & pricing disclosure
    expect(screen.getByText('Illustrative workspace previews.')).toBeInTheDocument();
    expect(
      screen.getByText('Illustrative pricing. Plans, limits, and billing are not yet available.'),
    ).toBeInTheDocument();

    // Zero inline base64 images & zero fabricated marketing stats
    const imgs = Array.from(container.querySelectorAll('img'));
    for (const img of imgs) {
      expect(img.getAttribute('src') ?? '').not.toMatch(/^data:/i);
    }

    const bodyText = document.body.textContent ?? '';
    expect(bodyText).not.toMatch(/trusted by\s+\d+/i);
    expect(bodyText).not.toMatch(/\d+[k+]\s+users/i);
    expect(bodyText).not.toMatch(/99\.9%/i);
    expect(bodyText).not.toMatch(/most popular/i);
    expect(bodyText).not.toMatch(/testimonial/i);
  }, 15_000);

  it('routes Try WikiMe to /chat without exposing workspace badge or Open WikiMe in header for signed-in users', () => {
    seedAuthenticatedStore();
    render(<LandingPage />);

    const header = screen.getByRole('banner');
    const tryWikiMeLink = within(header).getByRole('link', { name: 'Try WikiMe' });
    expect(tryWikiMeLink).toHaveAttribute('href', '/chat');
    expect(within(header).queryByText('Research Lab')).not.toBeInTheDocument();
    expect(within(header).queryByRole('link', { name: /open wikime/i })).not.toBeInTheDocument();
    expect(within(header).queryByRole('link', { name: /sign in/i })).not.toBeInTheDocument();

    const main = screen.getByRole('main');
    expect(
      within(main).getByRole('link', { name: 'Start your knowledge library' }),
    ).toHaveAttribute('href', '/chat');
  }, 15_000);

  it('intercepts nav clicks for smooth 60fps rAF scrolling, cancels on wheel, and jumps under reduced motion', () => {
    const rafCallbacks: FrameRequestCallback[] = [];
    const rafSpy = vi
      .spyOn(window, 'requestAnimationFrame')
      .mockImplementation((cb: FrameRequestCallback) => {
        rafCallbacks.push(cb);
        return rafCallbacks.length;
      });
    const cancelRafSpy = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {});
    const replaceStateSpy = vi.spyOn(window.history, 'replaceState');

    const { container } = render(<LandingPage />);
    const pricingEl = container.querySelector('#pricing') as HTMLElement;
    vi.spyOn(pricingEl, 'getBoundingClientRect').mockReturnValue({
      top: 1600,
      bottom: 2200,
      left: 0,
      right: 1200,
      width: 1200,
      height: 600,
      x: 0,
      y: 1600,
      toJSON: () => ({}),
    });
    Object.defineProperty(document.documentElement, 'scrollHeight', {
      configurable: true,
      value: 3200,
    });

    const header = screen.getByRole('banner');
    const pricingLink = within(header).getByRole('link', { name: 'Pricing' });
    const callsBeforeClick = rafCallbacks.length;
    fireEvent.click(pricingLink);

    expect(pricingLink).toHaveAttribute('aria-current', 'true');
    expect(replaceStateSpy).toHaveBeenCalledWith(null, '', '#pricing');
    expect(rafCallbacks.length).toBeGreaterThan(callsBeforeClick);

    // Advance scroll rAF frames and then simulate manual wheel interruption
    const firstScrollFrameIdx = rafCallbacks.length - 1;
    act(() => {
      rafCallbacks[firstScrollFrameIdx]?.(16);
      rafCallbacks[rafCallbacks.length - 1]?.(260);
    });
    expect(window.scrollTo).toHaveBeenCalled();

    fireEvent.wheel(window);
    expect(cancelRafSpy).toHaveBeenCalled();

    // Reduced motion jumps immediately without rAF scrolling
    rafSpy.mockClear();
    setReducedMotion(true);
    const onSelect = vi.fn();
    scrollToHomeSection('sources', onSelect);
    expect(onSelect).toHaveBeenCalledWith('sources');
    expect(replaceStateSpy).toHaveBeenCalledWith(null, '', '#sources');
    expect(rafSpy).not.toHaveBeenCalled();
  });

  it('preserves data-still and data-motion-paused attributes under prefers-reduced-motion', () => {
    setReducedMotion(true);
    const { container } = render(<LandingPage />);

    expect(container.querySelector('#features')).toHaveAttribute('data-still', 'true');
    expect(container.querySelector('#features')).toHaveAttribute('data-motion-paused', 'true');
    expect(container.querySelector('#sources')).toHaveAttribute('data-motion-paused', 'true');
  });
});

describe('Auth capabilities gating across SocialAuthButtons, LoginForm, and SignupFlow', () => {
  beforeEach(() => {
    resetAuthStore();
    mockReplace.mockReset();
    mockPush.mockReset();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('hides unavailable social providers and keeps password login usable', async () => {
    const fetchMock = mockCapabilitiesFetch({
      email_signup: { enabled: true },
      oauth: { google: { enabled: false }, github: { enabled: true } },
    });
    render(<LoginForm />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: /continue with google/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /continue with github/i })).not.toBeInTheDocument();
    expect(screen.getByLabelText(/email/i)).toBeEnabled();
    expect(screen.getByLabelText(/^password$/i)).toBeEnabled();
  });

  it('shows only Google when its capability is enabled', async () => {
    mockCapabilitiesFetch({
      email_signup: { enabled: true },
      oauth: { google: { enabled: true }, github: { enabled: true } },
    });
    render(<SocialAuthButtons onNavigate={vi.fn()} />);
    expect(await screen.findByRole('button', { name: /continue with google/i })).toBeEnabled();
    expect(screen.queryByRole('button', { name: /continue with github/i })).not.toBeInTheDocument();
  });

  it('disables SignupFlow form fields and shows nonsecret status message when email_signup.enabled is false', async () => {
    const user = userEvent.setup();
    const fetchMock = mockCapabilitiesFetch({
      email_signup: { enabled: false },
      oauth: {
        google: { enabled: false },
        github: { enabled: true },
      },
    });

    render(<SignupFlow />);

    const statusBanner = await screen.findByRole('status');
    expect(statusBanner).toHaveTextContent(
      'Email sign-up is not enabled in this environment. Use an enabled sign-in provider or sign in with an existing account.',
    );

    expect(screen.getByLabelText(/display name/i)).toBeDisabled();
    expect(screen.getByLabelText(/^email$/i)).toBeDisabled();
    expect(screen.getByLabelText(/^password$/i)).toBeDisabled();
    expect(screen.getByRole('button', { name: /show password/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /create account/i })).toBeDisabled();

    expect(screen.queryByRole('button', { name: /continue with google/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /continue with github/i })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /create account/i }));
    expect(
      fetchMock.mock.calls.filter(([url]) => url === '/api/v1/auth/signup/start'),
    ).toHaveLength(0);
  });

  it('hides providers when capabilities cannot be fetched', async () => {
    const fetchMock = vi.fn(async () => {
      throw new Error('Network error');
    });
    vi.stubGlobal('fetch', fetchMock);
    render(<SocialAuthButtons onNavigate={vi.fn()} />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByRole('button', { name: /continue with google/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /continue with github/i })).not.toBeInTheDocument();
  });
});
