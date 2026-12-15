import React from 'react';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PrivacyConsentModal } from '@/components/auth/PrivacyConsentModal';
import { fetchTokenUsage } from '@/lib/apiClient';
import type { AuthMeResponseDTO, AuthSessionResponseDTO, TokenUsageResponseDTO } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';

function resetAuthStore() {
  useAuthStore.getState().clearAuth();
  useAuthStore.setState({ authChecked: false });
}

function makeSessionPayload(
  overrides?: Partial<AuthSessionResponseDTO['user']>,
): AuthSessionResponseDTO {
  return {
    access_token: 'jwt.access.token',
    token_type: 'bearer',
    expires_in: 900,
    user: {
      id: 'usr_123',
      email: 'owner@wikime.dev',
      display_name: 'Alex Mercer',
      ...overrides,
    },
    workspace: {
      id: 'ws_123',
      org_id: 'org_123',
      name: 'Personal',
      role: 'owner',
    },
  };
}

function makePreferencesResponse(
  overrides?: Partial<AuthMeResponseDTO['user']>,
): AuthMeResponseDTO {
  return {
    user: {
      id: 'usr_123',
      email: 'owner@wikime.dev',
      display_name: 'Alex Mercer',
      share_testing_data: false,
      privacy_notice_acknowledged: true,
      privacy_notice_acknowledged_at: '2026-12-13T10:00:00Z',
      ...overrides,
    },
    workspace: {
      id: 'ws_123',
      org_id: 'org_123',
      name: 'Personal',
      role: 'owner',
    },
  };
}

describe('PrivacyConsentModal & authStore onboarding state', () => {
  beforeEach(() => {
    resetAuthStore();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('defaults privacyNoticeAcknowledged to true when omitted in setSession and opens only when false', () => {
    useAuthStore.getState().setSession(makeSessionPayload());
    expect(useAuthStore.getState().privacyNoticeAcknowledged).toBe(true);
    expect(useAuthStore.getState().shareTestingData).toBe(false);
    expect(useAuthStore.getState().privacyNoticeAcknowledgedAt).toBeNull();

    const { rerender } = render(<PrivacyConsentModal />);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    act(() => {
      useAuthStore.getState().setSession(
        makeSessionPayload({
          privacy_notice_acknowledged: false,
          share_testing_data: false,
          privacy_notice_acknowledged_at: null,
        }),
      );
    });

    rerender(<PrivacyConsentModal />);
    expect(screen.getByRole('dialog', { name: 'We value your privacy' })).toBeInTheDocument();

    act(() => {
      useAuthStore.getState().clearAuth();
    });
    expect(useAuthStore.getState().privacyNoticeAcknowledged).toBe(true);
    expect(useAuthStore.getState().shareTestingData).toBe(false);
    expect(useAuthStore.getState().privacyNoticeAcknowledgedAt).toBeNull();
  });

  it('renders ModalCard composition with visible heading, features, notice, and unchecked checkbox by default', () => {
    useAuthStore.getState().setSession(
      makeSessionPayload({
        privacy_notice_acknowledged: false,
      }),
    );

    render(<PrivacyConsentModal />);

    const dialog = screen.getByRole('dialog', { name: 'We value your privacy' });
    expect(dialog).toBeInTheDocument();
    expect(dialog).toHaveAttribute('data-modal-size', 'wide');
    expect(dialog).toHaveAttribute('data-modal-compact', 'true');
    expect(dialog).toHaveClass(
      'max-w-[720px]',
      'w-[calc(100vw-32px)]',
      'max-h-[calc(100dvh-2rem)]',
    );

    const headings = within(dialog).getAllByRole('heading', {
      level: 2,
      name: 'We value your privacy',
    });
    const visibleHeading = headings.find((heading) => !heading.classList.contains('sr-only'));
    expect(visibleHeading).toBeDefined();
    expect(visibleHeading).toBeVisible();

    expect(
      within(dialog).getByText(
        'Your personal knowledge stays private to your workspace. Choose whether you would also like to share anonymized data to help us test improvements.',
      ),
    ).toBeVisible();

    const isolationHeading = within(dialog).getByText('Workspace isolation');
    expect(isolationHeading).toBeVisible();
    expect(within(dialog).getByText('Testing & quality evaluation')).toBeVisible();
    const featureGrid = isolationHeading.closest('.grid');
    expect(featureGrid).toHaveClass('grid-cols-1', 'sm:grid-cols-2');

    expect(
      within(dialog).getByText(
        'You can review or update your privacy preferences anytime in Settings.',
      ),
    ).toBeVisible();

    const continueBtn = within(dialog).getByRole('button', { name: 'Continue' });
    const laterBtn = within(dialog).getByRole('button', { name: 'Decide later in Settings' });
    expect(continueBtn).toHaveClass('min-h-[44px]');
    expect(laterBtn).toHaveClass('min-h-[44px]');
    expect(continueBtn.parentElement).toHaveClass('sm:flex-row-reverse');

    const checkbox = within(dialog).getByRole('checkbox', {
      name: /share data for testing purposes/i,
    });
    expect(checkbox).not.toBeChecked();
  });

  it('persists share_testing_data=false on Continue when checkbox remains unchecked and closes dialog', async () => {
    const user = userEvent.setup();
    useAuthStore.getState().setSession(
      makeSessionPayload({
        privacy_notice_acknowledged: false,
      }),
    );

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      expect(url).toBe('/api/v1/auth/preferences');
      expect(init?.method).toBe('PATCH');
      expect(JSON.parse(String(init?.body))).toEqual({
        share_testing_data: false,
        acknowledge_privacy_notice: true,
      });

      return new Response(
        JSON.stringify(
          makePreferencesResponse({
            share_testing_data: false,
            privacy_notice_acknowledged: true,
            privacy_notice_acknowledged_at: '2026-12-13T10:05:00Z',
          }),
        ),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<PrivacyConsentModal />);

    await user.click(screen.getByRole('button', { name: 'Continue' }));

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(useAuthStore.getState().shareTestingData).toBe(false);
    expect(useAuthStore.getState().privacyNoticeAcknowledged).toBe(true);
    expect(useAuthStore.getState().privacyNoticeAcknowledgedAt).toBe('2026-12-13T10:05:00Z');
  });

  it('persists share_testing_data=true on Continue when checkbox is checked and updates authStore', async () => {
    const user = userEvent.setup();
    useAuthStore.getState().setSession(
      makeSessionPayload({
        privacy_notice_acknowledged: false,
      }),
    );

    let resolveRequest!: (value: Response) => void;
    const fetchMock = vi.fn(
      () =>
        new Promise<Response>((resolve) => {
          resolveRequest = resolve;
        }),
    );
    vi.stubGlobal('fetch', fetchMock);

    render(<PrivacyConsentModal />);

    const checkbox = screen.getByRole('checkbox', {
      name: /share data for testing purposes/i,
    });
    await user.click(checkbox);
    expect(checkbox).toBeChecked();

    await user.click(screen.getByRole('button', { name: 'Continue' }));

    const savingButton = await screen.findByRole('button', { name: 'Saving preferences...' });
    expect(savingButton).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Decide later in Settings' })).toBeDisabled();
    expect(checkbox).toBeDisabled();

    resolveRequest(
      new Response(
        JSON.stringify(
          makePreferencesResponse({
            share_testing_data: true,
            privacy_notice_acknowledged: true,
            privacy_notice_acknowledged_at: '2026-12-13T10:10:00Z',
          }),
        ),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    );

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [, requestInit] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    expect(JSON.parse(String(requestInit.body))).toEqual({
      share_testing_data: true,
      acknowledge_privacy_notice: true,
    });
    expect(useAuthStore.getState().shareTestingData).toBe(true);
    expect(useAuthStore.getState().privacyNoticeAcknowledged).toBe(true);
    expect(useAuthStore.getState().privacyNoticeAcknowledgedAt).toBe('2026-12-13T10:10:00Z');
  });

  it('persists share_testing_data=false when clicking Decide later in Settings', async () => {
    const user = userEvent.setup();
    useAuthStore.getState().setSession(
      makeSessionPayload({
        privacy_notice_acknowledged: false,
      }),
    );

    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))).toEqual({
        share_testing_data: false,
        acknowledge_privacy_notice: true,
      });
      return new Response(
        JSON.stringify(
          makePreferencesResponse({
            share_testing_data: false,
            privacy_notice_acknowledged: true,
          }),
        ),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<PrivacyConsentModal />);

    await user.click(screen.getByRole('checkbox', { name: /share data for testing purposes/i }));
    await user.click(screen.getByRole('button', { name: 'Decide later in Settings' }));

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });

    expect(useAuthStore.getState().shareTestingData).toBe(false);
    expect(useAuthStore.getState().privacyNoticeAcknowledged).toBe(true);
  });

  it('acknowledges privacy notice with share_testing_data=false when dismissed via close button while uncontrolled', async () => {
    const user = userEvent.setup();
    useAuthStore.getState().setSession(
      makeSessionPayload({
        privacy_notice_acknowledged: false,
      }),
    );

    const fetchMock = vi.fn(async (_input: RequestInfo | URL, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))).toEqual({
        share_testing_data: false,
        acknowledge_privacy_notice: true,
      });
      return new Response(
        JSON.stringify(
          makePreferencesResponse({
            share_testing_data: false,
            privacy_notice_acknowledged: true,
          }),
        ),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<PrivacyConsentModal />);

    await user.click(screen.getByRole('button', { name: 'Close dialog' }));

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(useAuthStore.getState().privacyNoticeAcknowledged).toBe(true);
  });

  it('delegates dismissal to onOpenChange without saving when explicitly controlled', async () => {
    const user = userEvent.setup();
    const onOpenChange = vi.fn();
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);

    render(<PrivacyConsentModal open={true} onOpenChange={onOpenChange} />);

    await user.click(screen.getByRole('button', { name: 'Close dialog' }));

    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('retains dialog open and surfaces role="alert" error when updateUserPreferences fails', async () => {
    const user = userEvent.setup();
    useAuthStore.getState().setSession(
      makeSessionPayload({
        privacy_notice_acknowledged: false,
      }),
    );

    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({ detail: 'Preferences service temporarily unavailable.' }),
        {
          status: 503,
          headers: { 'Content-Type': 'application/json' },
        },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    render(<PrivacyConsentModal />);

    await user.click(screen.getByRole('button', { name: 'Continue' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Preferences service temporarily unavailable.');
    expect(screen.getByRole('dialog', { name: 'We value your privacy' })).toBeInTheDocument();
    expect(useAuthStore.getState().privacyNoticeAcknowledged).toBe(false);
  });

  it('supports setUserProfileState and fetchTokenUsage helpers', async () => {
    useAuthStore.getState().setSession(makeSessionPayload());
    useAuthStore.getState().setUserProfileState({
      displayName: 'Alex M.',
      shareTestingData: true,
      privacyNoticeAcknowledged: true,
      privacyNoticeAcknowledgedAt: '2026-12-13T11:00:00Z',
    });

    expect(useAuthStore.getState().displayName).toBe('Alex M.');
    expect(useAuthStore.getState().shareTestingData).toBe(true);
    expect(useAuthStore.getState().privacyNoticeAcknowledged).toBe(true);
    expect(useAuthStore.getState().privacyNoticeAcknowledgedAt).toBe('2026-12-13T11:00:00Z');

    const usagePayload: TokenUsageResponseDTO = {
      period_days: 90,
      start_date: '2026-09-15',
      end_date: '2026-12-13',
      total_tokens: 12500,
      prompt_tokens: 8000,
      completion_tokens: 4500,
      total_requests: 14,
      active_days: 5,
      today_tokens: 1200,
      last_30_days_tokens: 9000,
      days: [
        {
          date: '2026-12-13',
          count: 1200,
          prompt_tokens: 800,
          completion_tokens: 400,
          request_count: 2,
        },
      ],
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      expect(input).toBe('/api/v1/usage/tokens?days=90');
      expect(init?.method).toBe('GET');
      return new Response(JSON.stringify(usagePayload), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    const result = await fetchTokenUsage(90);
    expect(result).toEqual(usagePayload);
  });
});
