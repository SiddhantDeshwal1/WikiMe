import React, { StrictMode } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import OAuthCallbackPage from '@/app/(auth)/auth/callback/page';
import type { AuthSessionResponseDTO } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';

const mockReplace = vi.fn();
let currentQueryString = '';

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: mockReplace,
    push: vi.fn(),
  }),
  useSearchParams: () => new URLSearchParams(currentQueryString),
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

function makeSessionPayload(token = 'oauth.jwt.token'): AuthSessionResponseDTO {
  return {
    access_token: token,
    token_type: 'bearer',
    expires_in: 900,
    user: {
      id: 'usr_oauth_1',
      email: 'oauth@wikime.dev',
      display_name: 'OAuth User',
    },
    workspace: {
      id: 'ws_oauth_1',
      org_id: 'org_oauth_1',
      name: 'Personal',
      role: 'owner',
    },
  };
}

describe('OAuthCallbackPage', () => {
  beforeEach(() => {
    resetAuthStore();
    currentQueryString = '';
    mockReplace.mockReset();
    vi.stubGlobal('fetch', vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('exchanges ?code once (even under StrictMode), populates authStore, and redirects to /chat', async () => {
    currentQueryString = 'code=one-use-code&provider=google&intent=authenticate';
    const fetchMock = vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify(makeSessionPayload('google.jwt.token')), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(
      <StrictMode>
        <OAuthCallbackPage />
      </StrictMode>,
    );

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith('/chat');
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/v1/auth/oauth/exchange');
    expect(init?.method).toBe('POST');
    expect(init?.credentials).toBe('include');
    expect(JSON.parse(String(init?.body))).toEqual({ code: 'one-use-code' });

    const state = useAuthStore.getState();
    expect(state.isAuthenticated).toBe(true);
    expect(state.accessToken).toBe('google.jwt.token');
    expect(state.email).toBe('oauth@wikime.dev');
  });

  it('exchanges link callback code, populates authStore, and redirects to /chat?connected=github', async () => {
    currentQueryString = 'code=link-code&provider=github&intent=link';
    const fetchMock = vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify(makeSessionPayload('github.link.jwt')), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(<OAuthCallbackPage />);

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith('/chat?connected=github');
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({ code: 'link-code' });
    expect(useAuthStore.getState().isAuthenticated).toBe(true);
    expect(useAuthStore.getState().accessToken).toBe('github.link.jwt');
  });

  it('renders email_collision instructions and Sign in with existing account link without calling /oauth/exchange', async () => {
    currentQueryString = 'error=email_collision&provider=google';
    const fetchMock = vi.mocked(global.fetch);

    render(<OAuthCallbackPage />);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/already exists/i);
    expect(alert).toHaveTextContent(/Google/i);
    expect(alert).toHaveTextContent(/Connected accounts/i);

    const signInLink = screen.getByRole('link', { name: /sign in with existing account/i });
    expect(signInLink).toHaveAttribute('href', '/login');
    expect(screen.getByRole('link', { name: /create an account/i })).toHaveAttribute(
      'href',
      '/signup',
    );
    expect(fetchMock).not.toHaveBeenCalled();
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('renders accessible alert and navigation links for oauth_access_denied and unverified_email', async () => {
    const fetchMock = vi.mocked(global.fetch);

    currentQueryString = 'error=oauth_access_denied&provider=github';
    const { unmount } = render(<OAuthCallbackPage />);

    let alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/GitHub authorization was cancelled/i);
    expect(screen.getByRole('link', { name: /back to sign in/i })).toHaveAttribute(
      'href',
      '/login',
    );
    expect(screen.getByRole('link', { name: /create an account/i })).toHaveAttribute(
      'href',
      '/signup',
    );
    unmount();

    currentQueryString = 'error=unverified_email&provider=google';
    render(<OAuthCallbackPage />);

    alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/Google account needs a verified email/i);
    expect(screen.getByRole('link', { name: /back to sign in/i })).toHaveAttribute(
      'href',
      '/login',
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('renders recovery alert when exchange returns INVALID_EXCHANGE_CODE', async () => {
    currentQueryString = 'code=expired-code&provider=google&intent=link';
    vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          detail: {
            code: 'INVALID_EXCHANGE_CODE',
            message: 'One-time code expired.',
          },
        }),
        { status: 400, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    render(<OAuthCallbackPage />);

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/sign-in session expired or is no longer valid/i);
    expect(screen.getByRole('link', { name: /return to workspace/i })).toHaveAttribute(
      'href',
      '/chat',
    );
    expect(screen.getByRole('link', { name: /sign in/i })).toHaveAttribute('href', '/login');
    expect(mockReplace).not.toHaveBeenCalled();
  });
});
