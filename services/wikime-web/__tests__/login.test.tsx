import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { LoginForm } from '@/components/auth/LoginForm';
import { SocialAuthButtons } from '@/components/auth/SocialAuthButtons';
import type { AuthSessionResponseDTO } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';

const mockReplace = vi.fn();
const mockPush = vi.fn();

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

describe('LoginForm', () => {
  beforeEach(() => {
    resetAuthStore();
    mockReplace.mockReset();
    mockPush.mockReset();
    vi.stubGlobal('fetch', vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('renders accessible email, password, social auth buttons, and create account link without guest bypass', () => {
    render(<LoginForm />);

    const emailInput = screen.getByLabelText(/email/i);
    const passwordInput = screen.getByLabelText(/^password$/i);
    const submitButton = screen.getByRole('button', { name: /sign in/i });
    const googleButton = screen.getByRole('button', { name: /continue with google/i });
    const githubButton = screen.getByRole('button', { name: /continue with github/i });
    const signupLink = screen.getByRole('link', { name: /create an account/i });

    expect(emailInput).toBeInTheDocument();
    expect(emailInput).toHaveAttribute('type', 'email');
    expect(passwordInput).toBeInTheDocument();
    expect(passwordInput).toHaveAttribute('type', 'password');
    expect(submitButton).toBeInTheDocument();
    expect(googleButton).toBeInTheDocument();
    expect(githubButton).toBeInTheDocument();
    expect(signupLink).toBeInTheDocument();
    expect(signupLink).toHaveAttribute('href', '/signup');

    expect(screen.queryByText(/continue as guest/i)).not.toBeInTheDocument();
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

  it('validates empty and malformed inputs before making network calls', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.mocked(global.fetch);
    render(<LoginForm />);

    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Email is required.');
    expect(fetchMock).not.toHaveBeenCalled();

    await user.type(screen.getByLabelText(/email/i), 'invalid-email');
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Please enter a valid email address.',
    );
    expect(fetchMock).not.toHaveBeenCalled();

    await user.clear(screen.getByLabelText(/email/i));
    await user.type(screen.getByLabelText(/email/i), 'owner@wikime.dev');
    await user.click(screen.getByRole('button', { name: /sign in/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Password is required.');
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('authenticates via POST /api/v1/auth/login, populates authStore, and redirects to /chat', async () => {
    const user = userEvent.setup();
    const session = makeSessionPayload();
    const fetchMock = vi.mocked(global.fetch).mockResolvedValueOnce(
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

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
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
    vi.mocked(global.fetch).mockResolvedValueOnce(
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
    vi.mocked(global.fetch).mockResolvedValueOnce(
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

  it('triggers OAuth start navigation for Google and GitHub via SocialAuthButtons', async () => {
    const user = userEvent.setup();
    const onGoogleNavigate = vi.fn();
    const { unmount } = render(<SocialAuthButtons onNavigate={onGoogleNavigate} />);

    const googleButton = screen.getByRole('button', { name: /continue with google/i });
    await user.click(googleButton);

    expect(onGoogleNavigate).toHaveBeenCalledTimes(1);
    expect(onGoogleNavigate).toHaveBeenCalledWith('/api/v1/auth/oauth/google/start');
    expect(googleButton).toBeDisabled();
    expect(screen.getByRole('button', { name: /continue with github/i })).toBeDisabled();
    unmount();

    const onGithubNavigate = vi.fn();
    render(<SocialAuthButtons onNavigate={onGithubNavigate} />);

    const githubButton = screen.getByRole('button', { name: /continue with github/i });
    await user.click(githubButton);

    expect(onGithubNavigate).toHaveBeenCalledTimes(1);
    expect(onGithubNavigate).toHaveBeenCalledWith('/api/v1/auth/oauth/github/start');
  });
});
