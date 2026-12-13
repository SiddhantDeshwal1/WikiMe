import React from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { ConnectedAccountsModal } from '@/components/auth/ConnectedAccountsModal';
import { UserAvatar } from '@/components/layout/UserAvatar';
import type { AuthIdentitiesResponseDTO } from '@/lib/dtos';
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

function makeIdentitiesPayload(
  overrides: Partial<AuthIdentitiesResponseDTO> = {},
): AuthIdentitiesResponseDTO {
  return {
    email: 'alex.mercer@wikime.dev',
    has_password: true,
    enabled_providers: ['google', 'github'],
    identities: [
      {
        provider: 'google',
        provider_email: 'alex.gmail@gmail.com',
        connected_at: '2026-12-01T10:00:00Z',
        can_unlink: true,
      },
    ],
    ...overrides,
  };
}

describe('Connected Accounts & UserAvatar integration', () => {
  beforeEach(() => {
    seedAuthenticatedStore();
    mockReplace.mockReset();
    vi.stubGlobal('fetch', vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('exposes Account Settings route from UserAvatar profile dropdown while keeping ConnectedAccountsModal functional', async () => {
    const user = userEvent.setup();
    vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify(makeIdentitiesPayload()), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    render(<UserAvatar />);

    await user.click(screen.getByRole('button', { name: 'User profile menu' }));
    const accountSettingsItem = await screen.findByRole('menuitem', {
      name: /account settings/i,
    });
    expect(accountSettingsItem).toHaveAttribute('href', '/settings');

    render(<ConnectedAccountsModal open={true} onOpenChange={vi.fn()} onNavigate={vi.fn()} />);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Connected accounts')).toBeInTheDocument();
    expect(await within(dialog).findByText('alex.gmail@gmail.com')).toBeInTheDocument();
  });

  it('displays password status and Google/GitHub connected and disconnected states', async () => {
    const fetchMock = vi.mocked(global.fetch);

    // Case 1: has_password true, Google connected, GitHub not connected
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify(makeIdentitiesPayload()), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    const { unmount } = render(
      <ConnectedAccountsModal open={true} onOpenChange={vi.fn()} onNavigate={vi.fn()} />,
    );

    expect(await screen.findByText('Password configured')).toBeInTheDocument();
    expect(screen.getByText('Connected')).toBeInTheDocument();
    expect(screen.getByText('alex.gmail@gmail.com')).toBeInTheDocument();
    expect(screen.queryByText('Not connected')).not.toBeInTheDocument();
    unmount();

    // Case 2: has_password false, GitHub connected, Google not connected
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify(
          makeIdentitiesPayload({
            has_password: false,
            identities: [
              {
                provider: 'github',
                provider_email: 'alex@users.noreply.github.com',
                connected_at: '2026-12-01T10:00:00Z',
                can_unlink: false,
              },
            ],
          }),
        ),
        {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        },
      ),
    );

    render(<ConnectedAccountsModal open={true} onOpenChange={vi.fn()} onNavigate={vi.fn()} />);

    expect(await screen.findByText('No password set')).toBeInTheDocument();
    expect(screen.queryByText('alex@users.noreply.github.com')).not.toBeInTheDocument();
    expect(screen.getByText('Not connected')).toBeInTheDocument();
  });

  it('calls POST /api/v1/auth/oauth/{provider}/link/start with Bearer token and navigates to authorization_url', async () => {
    const user = userEvent.setup();
    const onNavigate = vi.fn();
    const fetchMock = vi.mocked(global.fetch);

    fetchMock
      .mockResolvedValueOnce(
        new Response(JSON.stringify(makeIdentitiesPayload({ identities: [] })), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            authorization_url: 'https://accounts.google.com/o/oauth2/v2/auth?state=link123',
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          },
        ),
      );

    render(<ConnectedAccountsModal open={true} onOpenChange={vi.fn()} onNavigate={onNavigate} />);

    const connectGoogleBtn = await screen.findByRole('button', { name: 'Connect Google' });
    await user.click(connectGoogleBtn);

    await waitFor(() => {
      expect(onNavigate).toHaveBeenCalledWith(
        'https://accounts.google.com/o/oauth2/v2/auth?state=link123',
      );
    });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const [linkUrl, linkInit] = fetchMock.mock.calls[1];
    expect(linkUrl).toBe('/api/v1/auth/oauth/google/link/start');
    expect(linkInit?.method).toBe('POST');
    expect(linkInit?.credentials).toBe('include');
    const headers = linkInit?.headers as Headers;
    expect(headers.get('Authorization')).toBe('Bearer active.jwt.token');
  });

  it('requires inline confirmation and calls DELETE /api/v1/auth/identities/google before updating state and status announcement', async () => {
    const user = userEvent.setup();
    const fetchMock = vi.mocked(global.fetch);

    fetchMock
      .mockResolvedValueOnce(
        new Response(JSON.stringify(makeIdentitiesPayload()), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify(
            makeIdentitiesPayload({
              identities: [],
            }),
          ),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          },
        ),
      );

    render(<ConnectedAccountsModal open={true} onOpenChange={vi.fn()} onNavigate={vi.fn()} />);

    const disconnectGoogleBtn = await screen.findByRole('button', { name: 'Disconnect Google' });
    await user.click(disconnectGoogleBtn);

    expect(screen.getByText('Disconnect Google from your account?')).toBeInTheDocument();
    const confirmBtn = screen.getByRole('button', { name: 'Confirm disconnect Google' });
    await user.click(confirmBtn);

    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent('Disconnected Google.');
    });

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const [unlinkUrl, unlinkInit] = fetchMock.mock.calls[1];
    expect(unlinkUrl).toBe('/api/v1/auth/identities/google');
    expect(unlinkInit?.method).toBe('DELETE');
    expect(unlinkInit?.credentials).toBe('include');
    const headers = unlinkInit?.headers as Headers;
    expect(headers.get('Authorization')).toBe('Bearer active.jwt.token');

    expect(screen.queryByText('alex.gmail@gmail.com')).not.toBeInTheDocument();
    expect(screen.getAllByText('Not connected')).toHaveLength(1);
  });

  it('disables Disconnect button and shows guardrail helper text when can_unlink is false', async () => {
    vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify(
          makeIdentitiesPayload({
            has_password: false,
            identities: [
              {
                provider: 'google',
                provider_email: 'alex.gmail@gmail.com',
                connected_at: '2026-12-01T10:00:00Z',
                can_unlink: false,
              },
            ],
          }),
        ),
        {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        },
      ),
    );

    render(<ConnectedAccountsModal open={true} onOpenChange={vi.fn()} onNavigate={vi.fn()} />);

    const disconnectBtn = await screen.findByRole('button', { name: 'Disconnect Google' });
    expect(disconnectBtn).toBeDisabled();
    expect(
      screen.getByText(
        'Only active sign-in method — connect another account before disconnecting.',
      ),
    ).toBeInTheDocument();
  });
});
