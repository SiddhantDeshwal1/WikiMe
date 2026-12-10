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

  it('renders authentic WikiMe capabilities, honest fallback messaging, and auth CTAs without fake stats or simulated claims', () => {
    render(<LandingPage />);

    expect(
      screen.getByRole('heading', {
        level: 1,
        name: /save documents, notes, and transcripts in one structured index/i,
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

    // Authentic capabilities copy
    expect(screen.getAllByText(/\.txt, \.md, \.pdf, and \.docx/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText(/Upload mode/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText(/\/upload/i).length).toBeGreaterThanOrEqual(1);
    expect(
      screen.getAllByText(/Nothing found in your saved knowledge\./i).length,
    ).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/PostgreSQL auth, OTP & OAuth linking/i)).toBeInTheDocument();

    // Zero fake stats, simulated recall claims, or hardcoded 3 sources
    const bodyText = document.body.textContent ?? '';
    expect(bodyText).not.toMatch(/simulated recall/i);
    expect(bodyText).not.toMatch(/3 sources/i);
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
