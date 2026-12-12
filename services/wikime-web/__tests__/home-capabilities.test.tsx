import React from 'react';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LoginForm } from '@/components/auth/LoginForm';
import { SignupFlow } from '@/components/auth/SignupFlow';
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons';
import { LandingPage } from '@/components/home/LandingPage';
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

describe('LandingPage', () => {
  beforeEach(() => {
    resetAuthStore();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('renders OrbitHero, OrbitalGalleryHero, workflow strip, pricing disclosure, and visitor auth CTAs without fake claims', () => {
    const { container } = render(<LandingPage />);

    expect(
      screen.getByRole('heading', {
        level: 1,
        name: /your second brain,\s*ready when you are\./i,
      }),
    ).toBeInTheDocument();

    // Capsule nav items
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

    const getStartedLinks = screen.getAllByRole('link', { name: /get started/i });
    const signInLinks = screen.getAllByRole('link', { name: /sign in/i });
    expect(getStartedLinks.length).toBeGreaterThanOrEqual(3);
    expect(signInLinks.length).toBeGreaterThanOrEqual(2);
    for (const link of getStartedLinks) {
      expect(link).toHaveAttribute('href', '/signup');
    }
    for (const link of signInLinks) {
      expect(link).toHaveAttribute('href', '/login');
    }
    expect(screen.getByRole('link', { name: 'Start your knowledge library' })).toHaveAttribute(
      'href',
      '/signup',
    );
    expect(screen.queryByRole('link', { name: /open wikime/i })).not.toBeInTheDocument();

    // Workflow stages
    expect(screen.getByRole('heading', { level: 3, name: 'Capture' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 3, name: 'Review' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 3, name: 'Recall' })).toBeInTheDocument();

    // Illustrative workspace previews disclosure & pricing disclosure
    expect(screen.getByText('Illustrative workspace previews.')).toBeInTheDocument();
    expect(
      screen.getByText('Illustrative pricing. Plans, limits, and billing are not yet available.'),
    ).toBeInTheDocument();

    // Pause motion sync button updates pressed state across both motion surfaces
    const pauseButtons = screen.getAllByRole('button', { name: /pause motion/i });
    expect(pauseButtons.length).toBeGreaterThanOrEqual(2);
    fireEvent.click(pauseButtons[0]!);
    expect(screen.getAllByRole('button', { name: /resume motion/i }).length).toBeGreaterThanOrEqual(
      2,
    );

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

  it('routes Open WikiMe and all primary actions to /chat with workspace chip for signed-in users', () => {
    seedAuthenticatedStore();
    render(<LandingPage />);

    const openCtas = screen.getAllByRole('link', { name: /open wikime/i });
    expect(openCtas.length).toBeGreaterThanOrEqual(2);
    for (const link of openCtas) {
      expect(link).toHaveAttribute('href', '/chat');
    }

    expect(screen.getByText('Research Lab')).toBeInTheDocument();

    const header = screen.getByRole('banner');
    const main = screen.getByRole('main');
    expect(within(header).queryByRole('link', { name: /get started/i })).not.toBeInTheDocument();
    expect(within(header).queryByRole('link', { name: /sign in/i })).not.toBeInTheDocument();
    expect(within(main).queryByRole('link', { name: /sign in/i })).not.toBeInTheDocument();

    for (const link of within(main).getAllByRole('link', { name: /get started/i })) {
      expect(link).toHaveAttribute('href', '/chat');
    }
    expect(
      within(main).getByRole('link', { name: 'Start your knowledge library' }),
    ).toHaveAttribute('href', '/chat');
  }, 15_000);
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
