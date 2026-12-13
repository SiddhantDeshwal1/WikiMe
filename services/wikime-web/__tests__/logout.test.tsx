import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient } from '@tanstack/react-query';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { UserAvatar } from '@/components/layout/UserAvatar';
import { QueryProvider } from '@/providers/QueryProvider';
import { getRegisteredQueryClient, registerQueryClient } from '@/lib/apiClient';
import { useAuthStore } from '@/stores/authStore';
import { useChatStore } from '@/stores/chatStore';
import { useIngestStore } from '@/stores/ingestStore';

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

function seedAuthenticatedStore(workspaceId = 'ws_99', userId = 'usr_42') {
  useAuthStore.getState().setSession({
    access_token: 'active.jwt.token',
    token_type: 'bearer',
    expires_in: 900,
    user: {
      id: userId,
      email: 'alex.mercer@wikime.dev',
      display_name: 'Alex Mercer',
    },
    workspace: {
      id: workspaceId,
      org_id: 'org_99',
      name: workspaceId === 'ws_99' ? 'Engineering' : 'Research',
      role: 'owner',
    },
  });
}

function seedUserScopedStores() {
  useChatStore.getState().setConversationId('conv_user_1');
  useChatStore.getState().appendUserMessage('Private user query');
  useIngestStore.getState().upsertDraft({
    ingest_id: 'ing_user_1',
    status: 'AWAITING_REVIEW',
    review_revision: 1,
    title: 'Private draft',
    summary: 'Private summary',
    topics: [],
    entities: [],
    claims: [],
    sources: [],
    extracted_text_preview: null,
    warnings: [],
    conflicts: [],
    failure: null,
    created_at: '2026-12-10T07:00:00Z',
    updated_at: '2026-12-10T07:00:00Z',
  });
}

describe('UserAvatar, Logout & Cache Isolation', () => {
  beforeEach(() => {
    registerQueryClient(null);
    useAuthStore.getState().clearAuth();
    seedAuthenticatedStore();
    seedUserScopedStores();
    mockReplace.mockReset();
    vi.stubGlobal('fetch', vi.fn());
  });

  afterEach(() => {
    registerQueryClient(null);
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('displays dynamic user identity in DropdownMenu01 profile menu', async () => {
    const user = userEvent.setup();
    render(<UserAvatar />);

    const trigger = screen.getByRole('button', { name: 'User profile menu' });
    expect(trigger).toHaveTextContent('AM');

    await user.click(trigger);

    expect(await screen.findByText('Alex Mercer')).toBeInTheDocument();
    expect(screen.getByText('alex.mercer@wikime.dev')).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /my profile/i })).toHaveAttribute(
      'href',
      '/profile',
    );
    expect(screen.getByRole('menuitem', { name: /account settings/i })).toHaveAttribute(
      'href',
      '/settings',
    );
    expect(screen.getByRole('menuitem', { name: /signout/i })).toBeInTheDocument();
  });

  it('calls POST /api/v1/auth/logout, clears auth/chat/ingest stores and QueryClient cache, and navigates to /login', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ status: 'ok' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(
      <QueryProvider>
        <UserAvatar />
      </QueryProvider>,
    );

    const registeredClient = getRegisteredQueryClient() as QueryClient;
    expect(registeredClient).toBeTruthy();
    registeredClient.setQueryData(['memories'], { items: [{ item_id: 'secret_item' }], total: 1 });
    expect(registeredClient.getQueryData(['memories'])).toBeDefined();
    expect(useChatStore.getState().messages).toHaveLength(1);
    expect(Object.keys(useIngestStore.getState().drafts)).toEqual(['ing_user_1']);

    await user.click(screen.getByRole('button', { name: 'User profile menu' }));
    const logoutItem = await screen.findByRole('menuitem', { name: /signout/i });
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
    expect(useChatStore.getState().messages).toHaveLength(0);
    expect(useChatStore.getState().conversationId).toBeNull();
    expect(Object.keys(useIngestStore.getState().drafts)).toHaveLength(0);
    expect(registeredClient.getQueryData(['memories'])).toBeUndefined();
  });

  it('clears QueryClient, chatStore, and ingestStore when switching workspaces', () => {
    const client = new QueryClient();
    registerQueryClient(client);
    client.setQueryData(['memories'], { items: [{ item_id: 'ws99_item' }], total: 1 });

    expect(useChatStore.getState().messages).toHaveLength(1);
    expect(Object.keys(useIngestStore.getState().drafts)).toEqual(['ing_user_1']);

    seedAuthenticatedStore('ws_other', 'usr_42');

    expect(client.getQueryData(['memories'])).toBeUndefined();
    expect(useChatStore.getState().messages).toHaveLength(0);
    expect(Object.keys(useIngestStore.getState().drafts)).toHaveLength(0);
  });

  it('still clears local auth and session caches and redirects to /login when logout request fails', async () => {
    const user = userEvent.setup();
    const client = new QueryClient();
    registerQueryClient(client);
    client.setQueryData(['search'], { results: [{ id: 's1' }], total: 1 });

    vi.mocked(global.fetch).mockRejectedValueOnce(new Error('Network offline'));

    render(<UserAvatar />);

    await user.click(screen.getByRole('button', { name: 'User profile menu' }));
    const logoutItem = await screen.findByRole('menuitem', { name: /signout/i });
    await user.click(logoutItem);

    await waitFor(() => {
      expect(mockReplace).toHaveBeenCalledWith('/login');
    });

    expect(useAuthStore.getState().isAuthenticated).toBe(false);
    expect(useAuthStore.getState().accessToken).toBeNull();
    expect(useChatStore.getState().messages).toHaveLength(0);
    expect(Object.keys(useIngestStore.getState().drafts)).toHaveLength(0);
    expect(client.getQueryData(['search'])).toBeUndefined();
  });
});
