import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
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

  it('renders public workflow, honest MVP Preview messaging, and auth CTAs for unauthenticated visitors without fake stats or testimonials', () => {
    render(<LandingPage />);

    expect(
      screen.getByRole('heading', {
        level: 1,
        name: /save links, notes, and transcripts in one structured index/i,
      }),
    ).toBeInTheDocument();

    const getStartedLinks = screen.getAllByRole('link', { name: /get started/i });
    const signInLinks = screen.getAllByRole('link', { name: /sign in/i });
    expect(getStartedLinks.length).toBeGreaterThanOrEqual(2);
    expect(signInLinks.length).toBeGreaterThanOrEqual(2);
    for (const link of getStartedLinks) {
      expect(link).toHaveAttribute('href', '/signup');
    }
    for (const link of signInLinks) {
      expect(link).toHaveAttribute('href', '/login');
    }

    expect(screen.queryByRole('link', { name: /open wikime/i })).not.toBeInTheDocument();

    // Workflow stages
    expect(screen.getByRole('heading', { level: 3, name: 'Capture' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 3, name: 'Organize' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 3, name: 'Recall' })).toBeInTheDocument();

    // Honest MVP Preview copy
    expect(
      screen.getByText(
        /MVP Preview — Simulated chat & capture streams while real account\/OAuth\/PostgreSQL auth is live/i,
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/Simulated stream/i)).toBeInTheDocument();
    expect(screen.getByText(/PostgreSQL Auth, OTP & OAuth Linking/i)).toBeInTheDocument();

    // Zero fake social proof / vanity numbers / testimonials
    const bodyText = document.body.textContent ?? '';
    expect(bodyText).not.toMatch(/trusted by\s+\d+/i);
    expect(bodyText).not.toMatch(/\d+[k+]\s+users/i);
    expect(bodyText).not.toMatch(/99\.9%/i);
    expect(bodyText).not.toMatch(/testimonial/i);
  });

  it('renders Open WikiMe CTA pointing to /chat and workspace chip for signed-in users', () => {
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
    expect(within(main).queryByRole('link', { name: /get started/i })).not.toBeInTheDocument();
    expect(within(main).queryByRole('link', { name: /sign in/i })).not.toBeInTheDocument();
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

  it('disables Google and GitHub buttons with nonsecret messages when disabled by /api/v1/auth/capabilities', async () => {
    const user = userEvent.setup();
    const onNavigate = vi.fn();
    mockCapabilitiesFetch({
      email_signup: { enabled: true },
      oauth: {
        google: { enabled: false },
        github: { enabled: false },
      },
    });

    render(<SocialAuthButtons onNavigate={onNavigate} />);

    const googleButton = screen.getByRole('button', { name: /continue with google/i });
    const githubButton = screen.getByRole('button', { name: /continue with github/i });

    await waitFor(() => {
      expect(googleButton).toBeDisabled();
      expect(githubButton).toBeDisabled();
    });

    const googleMessage = screen.getByText('Google sign-in is not enabled in this environment.');
    const githubMessage = screen.getByText('GitHub sign-in is not enabled in this environment.');
    expect(googleButton).toHaveAttribute('aria-describedby', googleMessage.id);
    expect(githubButton).toHaveAttribute('aria-describedby', githubMessage.id);

    // Ensure no secrets or env variable names leak into UI copy
    const pageText = document.body.textContent ?? '';
    expect(pageText).not.toMatch(/CLIENT_SECRET|CLIENT_ID|API_KEY/i);

    await user.click(googleButton);
    await user.click(githubButton);
    expect(onNavigate).not.toHaveBeenCalled();
  });

  it('keeps enabled provider active when only one OAuth provider is disabled in LoginForm', async () => {
    const fetchMock = mockCapabilitiesFetch({
      email_signup: { enabled: true },
      oauth: {
        google: { enabled: false },
        github: { enabled: true },
      },
    });

    render(<LoginForm />);

    const googleButton = screen.getByRole('button', { name: /continue with google/i });
    const githubButton = screen.getByRole('button', { name: /continue with github/i });

    await waitFor(() => {
      expect(googleButton).toBeDisabled();
    });
    expect(githubButton).toBeEnabled();
    expect(screen.getByText('Google sign-in is not enabled in this environment.')).toBeVisible();
    expect(
      screen.queryByText('GitHub sign-in is not enabled in this environment.'),
    ).not.toBeInTheDocument();

    // Email/password login remains usable
    expect(screen.getByLabelText(/email/i)).toBeEnabled();
    expect(screen.getByLabelText(/^password$/i)).toBeEnabled();
    expect(screen.getByRole('button', { name: /sign in/i })).toBeEnabled();
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/capabilities', {
      method: 'GET',
      credentials: 'include',
    });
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

    expect(screen.getByRole('button', { name: /continue with google/i })).toBeDisabled();
    expect(screen.getByRole('button', { name: /continue with github/i })).toBeEnabled();

    await user.click(screen.getByRole('button', { name: /create account/i }));
    expect(
      fetchMock.mock.calls.filter(([url]) => url === '/api/v1/auth/signup/start'),
    ).toHaveLength(0);
  });

  it('falls back to enabled provider buttons if /api/v1/auth/capabilities fails', async () => {
    const fetchMock = vi.fn(async () => {
      throw new Error('Network error');
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<SocialAuthButtons onNavigate={vi.fn()} />);

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/capabilities', {
        method: 'GET',
        credentials: 'include',
      });
    });

    expect(screen.getByRole('button', { name: /continue with google/i })).toBeEnabled();
    expect(screen.getByRole('button', { name: /continue with github/i })).toBeEnabled();
  });
});
