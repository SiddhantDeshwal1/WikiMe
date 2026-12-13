import React from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { SettingsView } from '@/components/settings/SettingsView';
import { UserAvatar } from '@/components/layout/UserAvatar';
import { useAuthStore } from '@/stores/authStore';
import { useUIStore } from '@/stores/uiStore';

const mockPush = vi.fn();
const mockReplace = vi.fn();

const {
  mockUpdateUserPreferences,
  mockFetchConnectedIdentities,
  mockStartOAuthProviderLink,
  mockUnlinkOAuthProvider,
  mockLogoutSession,
  mockClearWorkspaceAndSessionCaches,
} = vi.hoisted(() => ({
  mockUpdateUserPreferences: vi.fn(),
  mockFetchConnectedIdentities: vi.fn(),
  mockStartOAuthProviderLink: vi.fn(),
  mockUnlinkOAuthProvider: vi.fn(),
  mockLogoutSession: vi.fn(),
  mockClearWorkspaceAndSessionCaches: vi.fn(),
}));

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    push: mockPush,
    replace: mockReplace,
  }),
  usePathname: () => '/settings',
}));

vi.mock('@/lib/apiClient', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/apiClient')>();
  return {
    ...actual,
    updateUserPreferences: mockUpdateUserPreferences,
    fetchConnectedIdentities: mockFetchConnectedIdentities,
    startOAuthProviderLink: mockStartOAuthProviderLink,
    unlinkOAuthProvider: mockUnlinkOAuthProvider,
    logoutSession: mockLogoutSession,
    clearWorkspaceAndSessionCaches: mockClearWorkspaceAndSessionCaches,
  };
});

function seedAuthenticatedUser(overrides?: {
  shareTestingData?: boolean;
  privacyNoticeAcknowledgedAt?: string | null;
}) {
  useAuthStore.getState().setSession({
    access_token: 'test-access-token',
    token_type: 'bearer',
    expires_in: 900,
    user: {
      id: 'usr_42',
      email: 'alex.mercer@wikime.dev',
      display_name: 'Alex Mercer',
      share_testing_data: overrides?.shareTestingData ?? false,
      privacy_notice_acknowledged: true,
      privacy_notice_acknowledged_at:
        overrides?.privacyNoticeAcknowledgedAt !== undefined
          ? overrides.privacyNoticeAcknowledgedAt
          : '2026-12-10T12:00:00Z',
    },
    workspace: {
      id: 'ws_99',
      org_id: 'org_99',
      name: 'Engineering',
      role: 'owner',
    },
  });
}

describe('SettingsView (/settings) & UserAvatar menu navigation', () => {
  beforeEach(() => {
    mockPush.mockReset();
    mockReplace.mockReset();
    mockUpdateUserPreferences.mockReset();
    mockFetchConnectedIdentities.mockReset();
    mockStartOAuthProviderLink.mockReset();
    mockUnlinkOAuthProvider.mockReset();
    mockLogoutSession.mockReset();
    mockClearWorkspaceAndSessionCaches.mockReset();

    useUIStore.setState({
      isIncognitoMode: false,
      isThinkModeActive: false,
    });

    seedAuthenticatedUser();

    mockFetchConnectedIdentities.mockResolvedValue({
      email: 'alex.mercer@wikime.dev',
      has_password: true,
      enabled_providers: ['google'],
      identities: [
        {
          provider: 'google',
          provider_email: 'alex.gmail@gmail.com',
          connected_at: '2026-12-01T10:00:00Z',
          can_unlink: true,
        },
      ],
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    useAuthStore.getState().clearAuth();
  });

  it('renders account info, embedded connected accounts, upload bounds, and quick links', async () => {
    render(<SettingsView />);

    expect(screen.getByRole('heading', { name: 'Settings' })).toBeInTheDocument();
    expect(screen.getByDisplayValue('Alex Mercer')).toBeInTheDocument();
    expect(screen.getByText('Verified')).toBeInTheDocument();
    expect(screen.getByText('usr_42')).toBeInTheDocument();
    expect(screen.getByText('Engineering')).toBeInTheDocument();
    expect(screen.getByText('owner')).toBeInTheDocument();
    expect(screen.getByText('org_99')).toBeInTheDocument();

    expect(screen.getByRole('link', { name: /view ai token usage/i })).toHaveAttribute(
      'href',
      '/profile',
    );

    expect(await screen.findByText('Password configured')).toBeInTheDocument();
    expect(screen.getByText('alex.gmail@gmail.com')).toBeInTheDocument();

    expect(screen.getByText('Max 5 files per batch')).toBeInTheDocument();
    expect(screen.getByText('10 MiB per file')).toBeInTheDocument();
    expect(screen.getByText('25 MiB total')).toBeInTheDocument();
    expect(screen.getByText('.txt, .md, .markdown, .pdf, .docx')).toBeInTheDocument();

    expect(screen.getByRole('link', { name: /ai token usage & profile/i })).toHaveAttribute(
      'href',
      '/profile',
    );
    expect(screen.getByRole('link', { name: /knowledge chat/i })).toHaveAttribute('href', '/chat');
    expect(screen.getByRole('link', { name: /dead reports triage/i })).toHaveAttribute(
      'href',
      '/triage',
    );
    expect(screen.getByRole('link', { name: /conflict resolution/i })).toHaveAttribute(
      'href',
      '/conflicts',
    );
  });

  it('updates display name via updateUserPreferences and shows toast confirmation', async () => {
    const user = userEvent.setup();
    const toastSuccessSpy = vi.spyOn(toast, 'success').mockImplementation(() => 'toast-1');

    mockUpdateUserPreferences.mockResolvedValueOnce({
      user: {
        id: 'usr_42',
        email: 'alex.mercer@wikime.dev',
        display_name: 'Alex Updated',
      },
      workspace: {
        id: 'ws_99',
        org_id: 'org_99',
        name: 'Engineering',
        role: 'owner',
      },
    });

    render(<SettingsView />);
    await screen.findByText('Password configured');

    const nameInput = screen.getByLabelText('Display name');
    await user.clear(nameInput);
    await user.type(nameInput, '  Alex Updated  ');
    await user.click(screen.getByRole('button', { name: 'Save name' }));

    await waitFor(() => {
      expect(mockUpdateUserPreferences).toHaveBeenCalledWith({
        display_name: 'Alex Updated',
      });
    });

    expect(useAuthStore.getState().displayName).toBe('Alex Updated');
    expect(toastSuccessSpy).toHaveBeenCalledWith('Profile updated');
  });

  it('toggles privacy testing data preference and temporary chat / think mode switches', async () => {
    const user = userEvent.setup();
    mockUpdateUserPreferences.mockResolvedValueOnce({
      user: {
        id: 'usr_42',
        email: 'alex.mercer@wikime.dev',
        display_name: 'Alex Mercer',
        share_testing_data: true,
        privacy_notice_acknowledged: true,
        privacy_notice_acknowledged_at: '2026-12-13T09:00:00Z',
      },
      workspace: {
        id: 'ws_99',
        org_id: 'org_99',
        name: 'Engineering',
        role: 'owner',
      },
    });

    render(<SettingsView />);
    await screen.findByText('Password configured');

    const privacySwitch = screen.getByRole('switch', {
      name: /share data for testing purposes/i,
    });
    expect(privacySwitch).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByText(/Privacy notice status: Acknowledged/i)).toBeInTheDocument();

    await user.click(privacySwitch);

    await waitFor(() => {
      expect(mockUpdateUserPreferences).toHaveBeenCalledWith({
        share_testing_data: true,
        acknowledge_privacy_notice: true,
      });
    });
    expect(privacySwitch).toHaveAttribute('aria-checked', 'true');

    const temporaryChatSwitch = screen.getByRole('switch', { name: /temporary chat mode/i });
    expect(temporaryChatSwitch).toHaveAttribute('aria-checked', 'false');
    await user.click(temporaryChatSwitch);
    expect(useUIStore.getState().isIncognitoMode).toBe(true);
    expect(temporaryChatSwitch).toHaveAttribute('aria-checked', 'true');

    const thinkSwitch = screen.getByRole('switch', { name: /think mode/i });
    expect(thinkSwitch).toHaveAttribute('aria-checked', 'false');
    await user.click(thinkSwitch);
    expect(useUIStore.getState().isThinkModeActive).toBe(true);
    expect(thinkSwitch).toHaveAttribute('aria-checked', 'true');
  });

  it('previews AlertStack test alerts and logs out cleanly', async () => {
    const user = userEvent.setup();
    mockLogoutSession.mockResolvedValueOnce(undefined);

    render(<SettingsView />);
    await screen.findByText('Password configured');

    expect(screen.getByText('Preferences synced')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Send test alert' }));
    expect(screen.getByText('Knowledge source indexed')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Log out' }));

    await waitFor(() => {
      expect(mockLogoutSession).toHaveBeenCalledTimes(1);
      expect(mockClearWorkspaceAndSessionCaches).toHaveBeenCalledTimes(1);
      expect(mockReplace).toHaveBeenCalledWith('/login');
    });
    expect(useAuthStore.getState().isAuthenticated).toBe(false);
  });

  it('adds Profile and Settings items before Connected accounts in UserAvatar menu', async () => {
    const user = userEvent.setup();
    render(<UserAvatar />);

    await user.click(screen.getByRole('button', { name: 'User profile menu' }));

    const menuItems = await screen.findAllByRole('menuitem');
    expect(menuItems.map((item) => item.textContent?.trim())).toEqual([
      'Profile',
      'Settings',
      'Connected accounts',
      'Log out',
    ]);

    await user.click(screen.getByRole('menuitem', { name: 'Profile' }));
    expect(mockPush).toHaveBeenCalledWith('/profile');

    await user.click(screen.getByRole('button', { name: 'User profile menu' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Settings' }));
    expect(mockPush).toHaveBeenCalledWith('/settings');
  });
});
