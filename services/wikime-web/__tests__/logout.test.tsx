import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { UserAvatar } from '@/components/layout/UserAvatar';
import { useAuthStore } from '@/stores/authStore';

const mockReplace = vi.fn();

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    replace: mockReplace,
    push: vi.fn(),
  }),
}));

beforeAll(() => {
  if (typeof globalThis.ResizeObserver === 'undefined') {
    globalThis.ResizeObserver = class ResizeObserver {
      observe() {}
      unobserve() {}
      disconnect() {}
    };
  }
});

function seedAuthenticatedStore() {
  useAuthStore.getState().setSession({
    access_token: 'active.jwt.token',
    token_type: 'bearer',
    expires_in: 900,
    user: {
      id: 'usr_42',
      email: 'alex.mercer@wikime.dev',
      display_name: 'Alex Mercer',
    },
    workspace: {
      id: 'ws_99',
      org_id: 'org_99',
      name: 'Engineering',
      role: 'owner',
    },
  });
}

describe('UserAvatar & Logout flow', () => {
  beforeEach(() => {
    seedAuthenticatedStore();
    mockReplace.mockReset();
    vi.stubGlobal('fetch', vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('displays dynamic user identity and workspace in profile menu', async () => {
    const user = userEvent.setup();
    render(<UserAvatar />);

    const trigger = screen.getByRole('button', { name: 'User profile menu' });
    expect(trigger).toHaveTextContent('AM');

    await user.click(trigger);

    expect(await screen.findByText('Alex Mercer')).toBeInTheDocument();
    expect(screen.getByText('alex.mercer@wikime.dev')).toBeInTheDocument();
    expect(screen.getByText('Workspace: Engineering')).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /log out/i })).toBeInTheDocument();
  });

  it('calls POST /api/v1/auth/logout, clears authStore, and navigates to /login', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ status: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(<UserAvatar />);

    await user.click(screen.getByRole('button', { name: 'User profile menu' }));
    const logoutItem = await screen.findByRole('menuitem', { name: /log out/i });
    await user.click(logoutItem);

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith('/login');
    });

    expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/logout', {
      method: 'POST',
      credentials: 'include',
      headers: {
        Authorization: 'Bearer active.jwt.token',
      },
    });

    const state = useAuthStore.getState();
    expect(state.isAuthenticated).toBe(false);
    expect(state.accessToken).toBeNull();
    expect(state.displayName).toBeNull();
    expect(state.email).toBeNull();
  });

  it('still clears local auth state and redirects to /login when logout request fails', async () => {
    const user = userEvent.setup();
    vi.mocked(global.fetch).mockRejectedValueOnce(new Error('Network offline'));

    render(<UserAvatar />);

    await user.click(screen.getByRole('button', { name: 'User profile menu' }));
    const logoutItem = await screen.findByRole('menuitem', { name: /log out/i });
    await user.click(logoutItem);

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith('/login');
    });

    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(useAuthStore.getState().accessToken).toBeNull();
  });
});
