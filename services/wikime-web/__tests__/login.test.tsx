import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LoginForm } from '@/components/auth/LoginForm';
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons';
import type { AuthCapabilitiesDTO, AuthSessionResponseDTO } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';

const mockReplace = vi.fn();
const mockPush = vi.fn();

const DEFAULT_CAPABILITIES: AuthCapabilitiesDTO = {
  email_signup: { enabled: true },
  oauth: {
    google: { enabled: true },
    github: { enabled: true },
  },
};

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: mockReplace,
    push: mockPush,
  }),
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

function makeSessionPayload(): AuthSessionResponseDTO {
  return {
    access_token: 'jwt.access.token',
    token_type: 'bearer',
    expires_in: 900,
    user: {
      id: 'usr_123',
      email: 'owner@wikime.dev',
      display_name: 'Alex Mercer',
    },
    workspace: {
      id: 'ws_123',
      org_id: 'org_123',
      name: 'Personal',
      role: 'owner',
    },
  };
}

function setupFetchMock(
  loginResponder?: (url: string, init?: RequestInit) => Response | Promise<Response>,
) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input.toString();
    if (url === '/api/v1/auth/capabilities') {
      return new Response(JSON.stringify(DEFAULT_CAPABILITIES), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (loginResponder) {
      return loginResponder(url, init);
    }
    return new Response(JSON.stringify({ detail: `Unexpected fetch: ${url}` }), {
      status: 500,
      headers: { 'Content-Type': 'application/json' },
    });
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

describe('LoginForm', () => {
  beforeEach(() => {
    resetAuthStore();
    mockReplace.mockReset();
    mockPush.mockReset();
    setupFetchMock();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('renders accessible email, password, social auth buttons, and create account link without guest bypass', async () => {
    render(<LoginForm />);

    const heading = screen.getByRole('heading', { name: /welcome back to wikime/i });
    const subtitle = screen.getByText('Sign in to your personal knowledge workspace.');
    const emailInput = screen.getByLabelText(/email/i);
    const passwordInput = screen.getByLabelText(/^password$/i);
    const submitButton = screen.getByRole('button', { name: /sign in/i });
    const googleButton = await screen.findByRole('button', { name: /continue with google/i });
    const separator = screen.getByRole('separator');
    const signupLink = screen.getByRole('link', { name: /create an account/i });
    const backLink = screen.getByRole('link', { name: /back to wikime/i });

    expect(heading).toBeInTheDocument();
    expect(subtitle).toBeInTheDocument();
    expect(emailInput).toBeInTheDocument();
    expect(emailInput).toHaveAttribute('type', 'email');
    expect(passwordInput).toBeInTheDocument();
    expect(passwordInput).toHaveAttribute('type', 'password');
    expect(submitButton).toBeInTheDocument();
    expect(separator).toBeInTheDocument();
    expect(googleButton).toBeInTheDocument();
    expect(
      submitButton.compareDocumentPosition(separator) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      separator.compareDocumentPosition(googleButton) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(screen.queryByRole('button', { name: /continue with github/i })).not.toBeInTheDocument();
    expect(signupLink).toBeInTheDocument();
    expect(signupLink).toHaveAttribute('href', '/signup');
    expect(backLink).toHaveAttribute('href', '/');

    expect(screen.queryByText(/continue as guest/i)).not.toBeInTheDocument();
    await waitFor(() => {
      expect(vi.mocked(global.fetch)).toHaveBeenCalledWith('/api/v1/auth/capabilities', {
        method: 'GET',
        credentials: 'include',
      });
    });
  });

  it('toggles password visibility with accessible aria-label and aria-pressed state', async () => {
    const user = userEvent.setup();
    render(<LoginForm />);

    const passwordInput = screen.getByLabelText(/^password$/i);
    const toggleButton = screen.getByRole('button', { name: /show password/i });

    expect(passwordInput).toHaveAttribute('type', 'password');
    expect(toggleButton).toHaveAttribute('aria-pressed', 'false');

    await user.click(toggleButton);

    expect(passwordInput).toHaveAttribute('type', 'text');
    const hideButton = screen.getByRole('button', { name: /hide password/i });
    expect(hideButton).toHaveAttribute('aria-pressed', 'true');

    await user.click(hideButton);

    expect(passwordInput).toHaveAttribute('type', 'password');
    expect(screen.getByRole('button', { name: /show password/i })).toHaveAttribute(
      'aria-pressed',
      'false',
    );
  });

  it('validates empty and malformed inputs before making login network calls', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.mocked(global.fetch);
    render(<LoginForm />);

    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Email is required.');
    expect(screen.getByLabelText(/email/i)).toHaveFocus();
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/v1/auth/login')).toHaveLength(0);

    await user.type(screen.getByLabelText(/email/i), 'invalid-email');
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Please enter a valid email address.',
    );
    expect(screen.getByLabelText(/email/i)).toHaveFocus();
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/v1/auth/login')).toHaveLength(0);

    await user.clear(screen.getByLabelText(/email/i));
    await user.type(screen.getByLabelText(/email/i), 'owner@wikime.dev');
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Password is required.');
    expect(screen.getByLabelText(/^password$/i)).toHaveFocus();
    expect(fetchMock.mock.calls.filter(([url]) => url === '/api/v1/auth/login')).toHaveLength(0);
  });

  it('authenticates via POST /api/v1/auth/login, populates authStore, and redirects to /chat', async () => {
    const user = userEvent.setup();
    const session = makeSessionPayload();
    const fetchMock = setupFetchMock(
      () =>
        new Response(JSON.stringify(session), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
    );

    render(<LoginForm />);

    await user.type(screen.getByLabelText(/email/i), '  owner@wikime.dev  ');
    await user.type(screen.getByLabelText(/^password$/i), 'CorrectHorseBatteryStaple!');
    await user.click(screen.getByRole('button', { name: /sign in/i }));

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith('/chat');
    });

    const loginCalls = fetchMock.mock.calls.filter(([url]) => url === '/api/v1/auth/login');
    expect(loginCalls).toHaveLength(1);
    const [url, init] = loginCalls[0];
    expect(url).toBe('/api/v1/auth/login');
    expect(init?.method).toBe('POST');
    expect(init?.credentials).toBe('include');
    expect(JSON.parse(String(init?.body))).toEqual({
      email: 'owner@wikime.dev',
      password: 'CorrectHorseBatteryStaple!',
    });

    const state = useAuthStore.getState();
    expect(state.isAuthenticated).toBe(true);
    expect(state.accessToken).toBe('jwt.access.token');
    expect(state.displayName).toBe('Alex Mercer');
    expect(state.email).toBe('owner@wikime.dev');
    expect(state.workspaceName).toBe('Personal');
  });

  it('displays generic 401 error alert without storing session or navigating', async () => {
    const user = userEvent.setup();
    setupFetchMock(
      () =>
        new Response(JSON.stringify({ detail: 'Invalid email or password.' }), {
          status: 401,
          headers: { 'Content-Type': 'application/json' },
        }),
    );

    render(<LoginForm />);

    await user.type(screen.getByLabelText(/email/i), 'owner@wikime.dev');
    await user.type(screen.getByLabelText(/^password$/i), 'wrong-password');
    await user.click(screen.getByRole('button', { name: /sign in/i }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Invalid email or password.');
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(useAuthStore.getState().accessToken).toBeNull();
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('displays rate-limit feedback with Retry-After duration on HTTP 429', async () => {
    const user = userEvent.setup();
    setupFetchMock(
      () =>
        new Response(JSON.stringify({ detail: 'Too many failed attempts.' }), {
          status: 429,
          headers: {
            'Content-Type': 'application/json',
            'Retry-After': '120',
          },
        }),
    );

    render(<LoginForm />);

    await user.type(screen.getByLabelText(/email/i), 'owner@wikime.dev');
    await user.type(screen.getByLabelText(/^password$/i), 'wrong-password');
    await user.click(screen.getByRole('button', { name: /sign in/i }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/too many sign-in attempts/i);
    expect(alert).toHaveTextContent(/2 minutes/i);
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('displays account lockout alert with Retry-After duration on HTTP 423 without navigating', async () => {
    const user = userEvent.setup();
    setupFetchMock(
      () =>
        new Response(JSON.stringify({ detail: 'Account temporarily locked.' }), {
          status: 423,
          headers: {
            'Content-Type': 'application/json',
            'Retry-After': '180',
          },
        }),
    );

    render(<LoginForm />);

    await user.type(screen.getByLabelText(/email/i), 'owner@wikime.dev');
    await user.type(screen.getByLabelText(/^password$/i), 'wrong-password');
    await user.click(screen.getByRole('button', { name: /sign in/i }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/account temporarily locked/i);
    expect(alert).toHaveTextContent(/3 minutes/i);
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('starts Google OAuth and hides GitHub', async () => {
    const user = userEvent.setup();
    const onNavigate = vi.fn();
    render(<SocialAuthButtons onNavigate={onNavigate} />);
    const googleButton = await screen.findByRole('button', { name: /continue with google/i });
    await user.click(googleButton);
    expect(onNavigate).toHaveBeenCalledWith('/api/v1/auth/oauth/google/start');
    expect(googleButton).toBeDisabled();
    expect(screen.queryByRole('button', { name: /continue with github/i })).not.toBeInTheDocument();
  });
});
