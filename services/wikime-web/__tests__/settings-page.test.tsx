import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useAuthStore } from '@/stores/authStore';
import { useUIStore } from '@/stores/uiStore';
import { SettingsView } from '@/components/settings/SettingsView';
import { AccountSettingsView } from '@/components/settings/AccountSettingsView';
import { PrivacySettingsView } from '@/components/settings/PrivacySettingsView';
import { SubscriptionSettingsView } from '@/components/settings/SubscriptionSettingsView';
import { DataTransferView } from '@/components/settings/DataTransferView';
import { SettingsSidebarShell } from '@/components/settings/SettingsSidebarShell';
import { ProfileView } from '@/components/profile/ProfileView';
import { UserAvatar } from '@/components/layout/UserAvatar';

const mockPush = vi.fn();
const mockReplace = vi.fn();
const mockPrefetch = vi.fn();
let mockPathname = '/settings';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: mockPush, replace: mockReplace, prefetch: mockPrefetch }),
  usePathname: () => mockPathname,
}));

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
    warning: vi.fn(),
  },
}));

const {
  mockUpdateUserPreferences,
  mockFetchConnectedIdentities,
  mockStartOAuthProviderLink,
  mockUnlinkOAuthProvider,
  mockLogoutSession,
  mockClearWorkspaceAndSessionCaches,
  mockFetchTokenUsage,
  mockListMemories,
  mockListConversations,
  mockSubmitIngest,
} = vi.hoisted(() => ({
  mockUpdateUserPreferences: vi.fn(),
  mockFetchConnectedIdentities: vi.fn(),
  mockStartOAuthProviderLink: vi.fn(),
  mockUnlinkOAuthProvider: vi.fn(),
  mockLogoutSession: vi.fn(),
  mockClearWorkspaceAndSessionCaches: vi.fn(),
  mockFetchTokenUsage: vi.fn(),
  mockListMemories: vi.fn(),
  mockListConversations: vi.fn(),
  mockSubmitIngest: vi.fn(),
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
    fetchTokenUsage: mockFetchTokenUsage,
    listMemories: mockListMemories,
    listConversations: mockListConversations,
    submitIngest: mockSubmitIngest,
  };
});

function renderWithQuery(ui: React.ReactElement) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>);
}

describe('V1_042 Settings routes, Profile cleanup, SettingsSidebarShell, and DropdownMenu01 UserAvatar', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockPathname = '/settings';
    useAuthStore.getState().clearAuth();
    useAuthStore.getState().setAuth(
      'tok_test',
      {
        userId: 'usr_42',
        email: 'ada@wikime.dev',
        displayName: 'Ada Lovelace',
      },
      {
        workspaceId: 'org_99',
        workspaceName: 'Personal',
        role: 'owner',
      },
    );
    useAuthStore.getState().setUserProfileState({
      shareTestingData: false,
      privacyNoticeAcknowledged: false,
      privacyNoticeAcknowledgedAt: null,
    });
    useUIStore.setState({
      isIncognitoMode: false,
    });
    mockFetchConnectedIdentities.mockResolvedValue({
      email: 'ada@wikime.dev',
      has_password: true,
      enabled_providers: ['google'],
      identities: [],
    });
    mockUpdateUserPreferences.mockResolvedValue({
      user: {
        id: 'usr_42',
        email: 'ada@wikime.dev',
        display_name: 'Ada Byron',
        share_testing_data: true,
        privacy_notice_acknowledged: true,
        privacy_notice_acknowledged_at: '2026-12-13T10:30:00Z',
      },
    });
    mockLogoutSession.mockResolvedValue({ logged_out: true });
    mockFetchTokenUsage.mockResolvedValue({
      period_days: 365,
      start_date: '2026-01-01',
      end_date: '2026-12-13',
      total_tokens: 1200,
      prompt_tokens: 800,
      completion_tokens: 400,
      total_requests: 6,
      active_days: 3,
      today_tokens: 200,
      last_30_days_tokens: 1200,
      days: [],
    });
    mockListMemories.mockResolvedValue({
      items: [{ id: 'mem_1', title: 'Test note' }],
      total: 1,
      limit: 100,
      offset: 0,
    });
    mockListConversations.mockResolvedValue([
      { id: 'conv_1', title: 'First chat', updated_at: '2026-12-13T10:00:00Z' },
    ]);
    mockSubmitIngest.mockResolvedValue({
      batch_id: 'batch_1',
      rejected_files: [],
      items: [
        {
          ingest_id: 'ing_1',
          status: 'QUEUED',
          review_revision: 1,
          message: 'Queued 1 file for processing.',
          source_kind: 'file',
          source_filename: 'notes.md',
        },
      ],
    });
  });

  it('SettingsView (/settings) renders ONLY Connected accounts and Privacy testing data', async () => {
    renderWithQuery(<SettingsView />);

    await waitFor(() => {
      expect(mockFetchConnectedIdentities).toHaveBeenCalledTimes(1);
    });

    expect(screen.getByRole('heading', { name: 'Connected accounts' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Privacy testing data' })).toBeInTheDocument();

    const testingSwitch = screen.getByRole('switch', {
      name: /share data for testing purposes/i,
    });
    expect(testingSwitch).toHaveAttribute('aria-checked', 'false');

    // Verify removed sections from V1_042 /settings overview are absent
    expect(screen.queryByLabelText(/display name/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/usr_42/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/org_99/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/upload bounds/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/alertstack/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/think mode/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/temporary chat/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/quick navigation/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /log out/i })).not.toBeInTheDocument();

    await userEvent.click(testingSwitch);
    await waitFor(() => {
      expect(mockUpdateUserPreferences).toHaveBeenCalledWith({
        share_testing_data: true,
        acknowledge_privacy_notice: true,
      });
    });
  });

  it('AccountSettingsView (/settings/account) supports display name updates, Verified badge, and Connected accounts', async () => {
    renderWithQuery(<AccountSettingsView />);

    await waitFor(() => {
      expect(mockFetchConnectedIdentities).toHaveBeenCalledTimes(1);
    });

    expect(screen.getByText('Verified')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Connected accounts' })).toBeInTheDocument();

    const nameInput = screen.getByLabelText('Display name');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, 'Ada Byron');
    await userEvent.click(screen.getByRole('button', { name: 'Save name' }));

    await waitFor(() => {
      expect(mockUpdateUserPreferences).toHaveBeenCalledWith({
        display_name: 'Ada Byron',
      });
    });
  });

  it('PrivacySettingsView (/settings/privacy) manages testing data and Temporary chat mode', async () => {
    renderWithQuery(<PrivacySettingsView />);

    const testingSwitch = screen.getByRole('switch', {
      name: /share data for testing purposes/i,
    });
    const tempSwitch = screen.getByRole('switch', { name: /temporary chat mode/i });

    expect(testingSwitch).toHaveAttribute('aria-checked', 'false');
    expect(tempSwitch).toHaveAttribute('aria-checked', 'false');

    await userEvent.click(tempSwitch);
    expect(useUIStore.getState().isIncognitoMode).toBe(true);
  });

  it('SubscriptionSettingsView (/settings/subscription) shows Personal Preview, illustrative plans, and empty #invoices', () => {
    renderWithQuery(<SubscriptionSettingsView />);

    expect(screen.getByRole('heading', { name: 'Manage subscriptions' })).toBeInTheDocument();
    expect(screen.getAllByText('Personal Preview').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole('heading', { name: 'Invoices' })).toBeInTheDocument();
    expect(screen.getByText(/no invoices yet/i)).toBeInTheDocument();
  });

  it('DataTransferView (/settings/data) exports real JSON bundle and uploads validated files', async () => {
    const createObjectUrlSpy = vi.fn(() => 'blob:mock-export');
    const revokeObjectUrlSpy = vi.fn();
    Object.defineProperty(URL, 'createObjectURL', {
      value: createObjectUrlSpy,
      configurable: true,
      writable: true,
    });
    Object.defineProperty(URL, 'revokeObjectURL', {
      value: revokeObjectUrlSpy,
      configurable: true,
      writable: true,
    });

    renderWithQuery(<DataTransferView />);

    await userEvent.click(screen.getByRole('button', { name: /export json/i }));

    await waitFor(() => {
      expect(mockListMemories).toHaveBeenCalledWith({ limit: 100 });
      expect(mockListConversations).toHaveBeenCalledTimes(1);
    });
    expect(await screen.findByText(/downloaded wikime-export-/i)).toBeInTheDocument();

    const fileInput = screen.getByLabelText(/choose documents or notes to import/i);
    const noteFile = new File(['hello notes'], 'notes.md', { type: 'text/markdown' });
    fireEvent.change(fileInput, { target: { files: [noteFile] } });

    await userEvent.click(screen.getByRole('button', { name: /upload to queue/i }));
    await waitFor(() => {
      expect(mockSubmitIngest).toHaveBeenCalledWith({ files: [noteFile] }, undefined);
    });
    expect(await screen.findByText(/accepted 1 of 1 file/i)).toBeInTheDocument();
  });

  it('ProfileView (/profile) omits Personal · owner badge and calendar helper line', async () => {
    renderWithQuery(<ProfileView />);

    await waitFor(() => {
      expect(mockFetchTokenUsage).toHaveBeenCalled();
    });

    expect(screen.getByText('Ada Lovelace')).toBeInTheDocument();
    expect(screen.queryByText(/Personal · owner/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/^owner$/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/^Personal$/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Select a day on the calendar to inspect/i)).not.toBeInTheDocument();
  });

  it('SettingsSidebarShell exposes non-collapsible desktop sidebar, borderless Back to app, 5 routes, and live search filtering', async () => {
    mockPathname = '/settings/account';
    const user = userEvent.setup();
    renderWithQuery(
      <SettingsSidebarShell>
        <div>Settings body</div>
      </SettingsSidebarShell>,
    );

    const sidebarAside = screen.getByRole('complementary', { name: 'Settings navigation' });
    expect(sidebarAside).toHaveAttribute('data-collapsible', 'none');
    expect(sidebarAside).toHaveAttribute('data-state', 'expanded');

    // Removed chrome: WikiMe mark, "Settings" heading, collapse trigger, and "Back to chat"
    expect(screen.queryByText('WikiMe')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Settings' })).not.toBeInTheDocument();
    expect(screen.queryByText(/^Settings$/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /collapse/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /back to chat/i })).not.toBeInTheDocument();

    // Borderless "Back to app" link
    const backToAppLink = screen.getByRole('link', { name: 'Back to app' });
    expect(backToAppLink).toHaveAttribute('href', '/chat');
    expect(backToAppLink).toHaveClass('border-0', 'bg-transparent');

    // All 5 dedicated Settings sub-routes
    expect(screen.getByRole('link', { name: 'Profile' })).toHaveAttribute(
      'href',
      '/settings/profile',
    );
    expect(screen.getByRole('link', { name: 'Accounts' })).toHaveAttribute(
      'href',
      '/settings/account',
    );
    expect(screen.getByRole('link', { name: 'Privacy' })).toHaveAttribute(
      'href',
      '/settings/privacy',
    );
    expect(screen.getByRole('link', { name: 'Manage subscriptions' })).toHaveAttribute(
      'href',
      '/settings/subscription',
    );
    expect(screen.getByRole('link', { name: 'Export / import data' })).toHaveAttribute(
      'href',
      '/settings/data',
    );

    // Live Search bar filters Settings sections and handles empty matches
    const searchInput = screen.getByPlaceholderText('Search settings');
    await user.type(searchInput, 'privacy');

    expect(screen.getByRole('link', { name: 'Privacy' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Profile' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Accounts' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Manage subscriptions' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Export / import data' })).not.toBeInTheDocument();

    await user.clear(searchInput);
    await user.type(searchInput, 'nonexistent-query');
    expect(screen.getByText('No matching sections')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Privacy' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Clear search' }));
    expect(screen.getByRole('link', { name: 'Profile' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Privacy' })).toBeInTheDocument();
  });

  it('UserAvatar DropdownMenu01 renders Profile, Subscription, display-only Weekly limit pill + Gauge, Account Settings, and Signout without My Invoice', async () => {
    renderWithQuery(<UserAvatar circle />);

    const trigger = screen.getByRole('button');
    await userEvent.click(trigger);

    expect(screen.getByRole('menuitem', { name: /my profile/i })).toHaveAttribute(
      'href',
      '/profile',
    );
    expect(screen.getByRole('menuitem', { name: /my subscription/i })).toHaveAttribute(
      'href',
      '/settings/subscription',
    );
    expect(screen.queryByRole('menuitem', { name: /my invoice/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/my invoice/i)).not.toBeInTheDocument();

    // Display-only Weekly limit pill bar + circular Gauge (not a link or menuitem)
    const weeklyCard = document.querySelector('[data-slot="weekly-limit-card"]');
    expect(weeklyCard).not.toBeNull();
    expect(screen.getByText('Weekly limit')).toBeInTheDocument();
    expect(screen.getByRole('progressbar', { name: 'Weekly limit remaining' })).toBeInTheDocument();
    expect(weeklyCard?.querySelector('[data-slot="gauge"] svg')).not.toBeNull();
    expect(screen.queryByRole('link', { name: /weekly limit/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /weekly limit/i })).not.toBeInTheDocument();

    expect(screen.getByRole('menuitem', { name: /account settings/i })).toHaveAttribute(
      'href',
      '/settings',
    );

    const signoutItem = screen.getByRole('menuitem', { name: /signout/i });
    await userEvent.click(signoutItem);

    await waitFor(() => {
      expect(mockLogoutSession).toHaveBeenCalledTimes(1);
    });
    expect(mockClearWorkspaceAndSessionCaches).toHaveBeenCalledTimes(1);
    expect(mockReplace).toHaveBeenCalledWith('/login');
  });
});
