import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiFetch, refreshSession } from '@/lib/apiClient';
import type { AuthSessionResponseDTO } from '@/lib/dtos';
import { AuthGuard } from '@/providers/AuthGuard';
import { useAuthStore } from '@/stores/authStore';

const mockReplace = vi.fn();
let currentPathname = '/chat';

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: mockReplace,
    push: vi.fn(),
  }),
  usePathname: () => currentPathname,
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

function makeSessionPayload(token = 'refreshed.jwt.token'): AuthSessionResponseDTO {
  return {
    access_token: token,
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

describe('AuthGuard & Session Refresh', () => {
  beforeEach(() => {
    currentPathname = '/chat';
    resetAuthStore();
    mockReplace.mockReset();
    vi.stubGlobal('fetch', vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('bootstraps session via POST /api/v1/auth/refresh on mount and renders protected content', async () => {
    const fetchMock = vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify(makeSessionPayload()), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(
      <AuthGuard>
        <div>Protected Chat Workspace</div>
      </AuthGuard>,
    );

    expect(await screen.findByText('Protected Chat Workspace')).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/refresh', {
      method: 'POST',
      credentials: 'include',
    });
    expect(mockReplace).not.toHaveBeenCalled();

    const state = useAuthStore.getState();
    expect(state.isAuthenticated).toBe(true);
    expect(state.authChecked).toBe(true);
    expect(state.accessToken).toBe('refreshed.jwt.token');
  });

  it('redirects unauthenticated user on protected route to /login when refresh returns 401', async () => {
    vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Invalid refresh session.' }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(
      <AuthGuard>
        <div>Secret Dashboard</div>
      </AuthGuard>,
    );

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith('/login');
    });

    expect(screen.queryByText('Secret Dashboard')).not.toBeInTheDocument();
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(useAuthStore.getState().authChecked).toBe(true);
  });

  it('renders /login children when unauthenticated without redirect loop', async () => {
    currentPathname = '/login';
    vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'No cookie' }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(
      <AuthGuard>
        <div>Login Page Content</div>
      </AuthGuard>,
    );

    expect(await screen.findByText('Login Page Content')).toBeInTheDocument();
    await waitFor(() => {
      expect(useAuthStore.getState().authChecked).toBe(true);
    });
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('redirects already-authenticated user away from /login to /chat', async () => {
    currentPathname = '/login';
    useAuthStore.getState().setSession(makeSessionPayload('existing.jwt'));

    render(
      <AuthGuard>
        <div>Login Page Content</div>
      </AuthGuard>,
    );

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith('/chat');
    });
    expect(screen.queryByText('Login Page Content')).not.toBeInTheDocument();
  });

  it('renders /signup children when unauthenticated without redirect loop', async () => {
    currentPathname = '/signup';
    vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'No cookie' }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(
      <AuthGuard>
        <div>Signup Page Content</div>
      </AuthGuard>,
    );

    expect(await screen.findByText('Signup Page Content')).toBeInTheDocument();
    await waitFor(() => {
      expect(useAuthStore.getState().authChecked).toBe(true);
    });
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('redirects already-authenticated user away from /signup to /chat', async () => {
    currentPathname = '/signup';
    useAuthStore.getState().setSession(makeSessionPayload('existing.jwt'));

    render(
      <AuthGuard>
        <div>Signup Page Content</div>
      </AuthGuard>,
    );

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith('/chat');
    });
    expect(screen.queryByText('Signup Page Content')).not.toBeInTheDocument();
  });

  it('renders / immediately without blocking spinner while running silent background refresh when unauthenticated', async () => {
    currentPathname = '/';
    let resolveRefresh: ((value: Response) => void) | undefined;
    const pendingRefresh = new Promise<Response>((resolve) => {
      resolveRefresh = resolve;
    });
    const fetchMock = vi.mocked(global.fetch).mockReturnValueOnce(pendingRefresh);

    render(
      <AuthGuard>
        <div>Public Landing Content</div>
      </AuthGuard>,
    );

    // Public home renders synchronously without waiting for refresh or showing AuthLoadingState
    expect(screen.getByText('Public Landing Content')).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: /checking session/i })).not.toBeInTheDocument();

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/refresh', {
        method: 'POST',
        credentials: 'include',
      });
    });

    resolveRefresh?.(
      new Response(JSON.stringify({ detail: 'No cookie' }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    await waitFor(() => {
      expect(useAuthStore.getState().authChecked).toBe(true);
    });
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(screen.getByText('Public Landing Content')).toBeInTheDocument();
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('keeps authenticated users on / without redirecting and hydrates session via background refresh', async () => {
    currentPathname = '/';
    const fetchMock = vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify(makeSessionPayload('home.refreshed.jwt')), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(
      <AuthGuard>
        <div>Public Landing Content</div>
      </AuthGuard>,
    );

    expect(screen.getByText('Public Landing Content')).toBeInTheDocument();
    await waitFor(() => {
      expect(useAuthStore.getState().isAuthenticated).toBe(true);
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('renders /auth/callback children without calling refresh when unauthenticated', async () => {
    currentPathname = '/auth/callback';
    const fetchMock = vi.mocked(global.fetch);

    render(
      <AuthGuard>
        <div>OAuth Callback Content</div>
      </AuthGuard>,
    );

    expect(await screen.findByText('OAuth Callback Content')).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('renders /auth/callback children without calling refresh or redirecting when authenticated', async () => {
    currentPathname = '/auth/callback';
    const fetchMock = vi.mocked(global.fetch);
    useAuthStore.getState().setSession(makeSessionPayload('existing.jwt'));

    render(
      <AuthGuard>
        <div>OAuth Callback Content</div>
      </AuthGuard>,
    );

    expect(await screen.findByText('OAuth Callback Content')).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it('deduplicates concurrent refreshSession calls and retries apiFetch once after 401', async () => {
    const fetchMock = vi.mocked(global.fetch);

    let resolveRefresh: ((value: Response) => void) | undefined;
    const refreshPromise = new Promise<Response>((resolve) => {
      resolveRefresh = resolve;
    });

    fetchMock.mockReturnValueOnce(refreshPromise);

    const p1 = refreshSession();
    const p2 = refreshSession();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    resolveRefresh?.(
      new Response(JSON.stringify(makeSessionPayload('single.flight.jwt')), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    const [s1, s2] = await Promise.all([p1, p2]);
    expect(s1?.access_token).toBe('single.flight.jwt');
    expect(s2?.access_token).toBe('single.flight.jwt');

    fetchMock
      .mockResolvedValueOnce(new Response(null, { status: 401 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify(makeSessionPayload('retried.jwt')), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );

    const response = await apiFetch('/api/v1/auth/me');
    expect(response.status).toBe(200);
    expect(fetchMock).toHaveBeenCalledTimes(4);

    const retryHeaders = fetchMock.mock.calls[3][1]?.headers as Headers;
    expect(retryHeaders.get('Authorization')).toBe('Bearer retried.jwt');
  });
});
