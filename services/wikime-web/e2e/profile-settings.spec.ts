import { expect, test, type Page } from '@playwright/test';

interface DashboardMockState {
  displayName: string;
  shareTestingData: boolean;
  privacyNoticeAcknowledgedAt: string | null;
  googleLinked: boolean;
  identitiesRequests: number;
  usageRequests: number;
}

function buildHeatmapDays(daysCount: number) {
  const days = [];
  const start = Date.UTC(2026, 0, 1);
  for (let i = 0; i < daysCount; i += 1) {
    const dt = new Date(start + i * 86_400_000).toISOString().slice(0, 10);
    const active = i % 7 === 0 || i === daysCount - 1;
    const count = active ? 250 + (i % 5) * 100 : 0;
    days.push({
      date: dt,
      count,
      prompt_tokens: active ? Math.round(count * 0.65) : 0,
      completion_tokens: active ? count - Math.round(count * 0.65) : 0,
      request_count: active ? 2 : 0,
    });
  }
  return days;
}

async function setupDashboardMocks(page: Page, state: DashboardMockState): Promise<void> {
  await page.route('**/api/v1/auth/refresh', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        access_token: 'e2e_access_token_v1042',
        token_type: 'bearer',
        expires_in: 900,
        user: {
          id: 'usr_e2e_42',
          email: 'ada@wikime.dev',
          display_name: state.displayName,
          share_testing_data: state.shareTestingData,
          privacy_notice_acknowledged: Boolean(state.privacyNoticeAcknowledgedAt),
          privacy_notice_acknowledged_at: state.privacyNoticeAcknowledgedAt,
        },
        workspace: {
          id: 'ws_e2e_1',
          name: 'Personal',
          role: 'owner',
        },
      }),
    });
  });

  await page.route('**/api/v1/auth/me', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        user: {
          id: 'usr_e2e_42',
          email: 'ada@wikime.dev',
          display_name: state.displayName,
          share_testing_data: state.shareTestingData,
          privacy_notice_acknowledged: Boolean(state.privacyNoticeAcknowledgedAt),
          privacy_notice_acknowledged_at: state.privacyNoticeAcknowledgedAt,
        },
        workspace: {
          id: 'ws_e2e_1',
          name: 'Personal',
          role: 'owner',
        },
      }),
    });
  });

  await page.route('**/api/v1/auth/identities', async (route) => {
    state.identitiesRequests += 1;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        email: 'ada@wikime.dev',
        has_password: true,
        enabled_providers: ['google'],
        identities: state.googleLinked
          ? [
              {
                provider: 'google',
                provider_email: 'ada@gmail.com',
                linked_at: '2026-12-01T00:00:00Z',
                can_unlink: true,
              },
            ]
          : [],
      }),
    });
  });

  await page.route('**/api/v1/auth/preferences', async (route) => {
    const payload = route.request().postDataJSON() as {
      display_name?: string;
      share_testing_data?: boolean;
      acknowledge_privacy_notice?: boolean;
    };
    if (typeof payload.display_name === 'string') {
      state.displayName = payload.display_name;
    }
    if (typeof payload.share_testing_data === 'boolean') {
      state.shareTestingData = payload.share_testing_data;
    }
    if (payload.acknowledge_privacy_notice) {
      state.privacyNoticeAcknowledgedAt = '2026-12-13T18:00:00Z';
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        user: {
          id: 'usr_e2e_42',
          email: 'ada@wikime.dev',
          display_name: state.displayName,
          share_testing_data: state.shareTestingData,
          privacy_notice_acknowledged: Boolean(state.privacyNoticeAcknowledgedAt),
          privacy_notice_acknowledged_at: state.privacyNoticeAcknowledgedAt,
        },
      }),
    });
  });

  await page.route('**/api/v1/usage/tokens*', async (route) => {
    state.usageRequests += 1;
    const url = new URL(route.request().url());
    const periodDays = Number(url.searchParams.get('days') || '365');
    const days = buildHeatmapDays(periodDays);
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        period_days: periodDays,
        start_date: days[0]?.date ?? '2026-01-01',
        end_date: days[days.length - 1]?.date ?? '2026-12-13',
        total_tokens: 4200,
        prompt_tokens: 2800,
        completion_tokens: 1400,
        total_requests: 12,
        active_days: days.filter((d) => d.count > 0).length,
        today_tokens: 350,
        last_30_days_tokens: 1400,
        days,
      }),
    });
  });

  await page.route('**/api/v1/conversations', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify([
        {
          id: 'conv_e2e_1',
          title: 'Project kickoff',
          updated_at: '2026-12-13T12:00:00Z',
        },
      ]),
    });
  });

  await page.route('**/api/v1/conflicts/count*', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ pending_count: 1 }),
    });
  });

  await page.route('**/api/v1/ingest/dead*', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ dead_count: 0 }),
    });
  });

  await page.route('**/api/v1/memories*', async (route) => {
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        items: [
          {
            id: 'mem_e2e_1',
            title: 'Architecture decision',
            content: 'Use Redis read-through cache for hot endpoints.',
            created_at: '2026-12-12T08:00:00Z',
          },
        ],
        total: 1,
        limit: 100,
        offset: 0,
      }),
    });
  });
}

test.describe('V1_042 Chat Sidebar, DropdownMenu01, Settings AnimatedSidebar Subroutes & Profile Heatmap', () => {
  test('expands collapsed chat sidebar on rail click, opens DropdownMenu01, and navigates cleanly through /profile and all /settings/* routes', async ({
    page,
  }) => {
    const state: DashboardMockState = {
      displayName: 'Ada Lovelace',
      shareTestingData: false,
      privacyNoticeAcknowledgedAt: '2026-12-10T00:00:00Z',
      googleLinked: false,
      identitiesRequests: 0,
      usageRequests: 0,
    };

    await setupDashboardMocks(page, state);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    // Personalized typewriter hero & static planetary backdrop
    await expect(page.getByRole('heading', { level: 1 })).toContainText(
      /Hi Ada, what's on your mind\?/i,
    );
    await expect(page.locator('[data-planetary-static="true"]')).toBeVisible();
    await expect(page.locator('[data-planetary-static="true"] svg')).toHaveCount(0);

    // Chat Sidebar omits Settings link/button and expands when clicking collapsed aside
    const chatSidebar = page.getByRole('complementary', { name: 'Navigation sidebar' });
    await expect(chatSidebar).toBeVisible();
    await expect(chatSidebar.getByRole('link', { name: 'Settings' })).toHaveCount(0);
    await expect(chatSidebar.getByRole('button', { name: 'Settings' })).toHaveCount(0);

    await page.getByRole('button', { name: 'Collapse sidebar' }).click();
    await expect(chatSidebar).toHaveAttribute('data-state', 'collapsed');
    // Click lower rail spacer below icons so no modal drawer opens on top
    await chatSidebar.click({ position: { x: 24, y: 500 } });
    await expect(chatSidebar).toHaveAttribute('data-state', 'expanded');

    // DropdownMenu01 via UserAvatar
    const avatarTrigger = chatSidebar.getByRole('button', { name: 'User profile menu' });
    await avatarTrigger.click();
    await expect(page.getByRole('menuitem', { name: 'My Profile' })).toBeVisible();
    await expect(page.getByRole('menuitem', { name: 'My Subscription' })).toBeVisible();
    await expect(page.getByRole('menuitem', { name: 'My Invoice' })).toBeVisible();
    await expect(page.getByRole('menuitem', { name: 'Account Settings' })).toBeVisible();
    await expect(page.getByRole('menuitem', { name: 'Signout' })).toBeVisible();

    // Go to /profile -> verify cleaned UI (no Personal · owner pill, no calendar helper line)
    await page.getByRole('menuitem', { name: 'My Profile' }).click();
    await page.waitForURL('**/profile');
    await expect(page.getByRole('heading', { level: 1, name: 'Ada Lovelace' })).toBeVisible();
    await expect(page.getByText(/Personal · owner/i)).toHaveCount(0);
    await expect(page.getByText(/Select a day on the calendar to inspect/i)).toHaveCount(0);

    // AnimatedSidebar replaces Chat sidebar inside /profile & /settings*
    await expect(page.getByRole('complementary', { name: 'Navigation sidebar' })).toHaveCount(0);
    const settingsNav = page.getByRole('navigation', { name: /settings sections/i });
    await expect(settingsNav.getByRole('link', { name: 'Profile' })).toHaveAttribute(
      'href',
      '/settings/profile',
    );
    await expect(settingsNav.getByRole('link', { name: 'Accounts' })).toHaveAttribute(
      'href',
      '/settings/account',
    );
    await expect(settingsNav.getByRole('link', { name: 'Privacy' })).toHaveAttribute(
      'href',
      '/settings/privacy',
    );
    await expect(settingsNav.getByRole('link', { name: 'Manage subscriptions' })).toHaveAttribute(
      'href',
      '/settings/subscription',
    );
    await expect(settingsNav.getByRole('link', { name: 'Export / import data' })).toHaveAttribute(
      'href',
      '/settings/data',
    );

    // Visit /settings via direct URL -> Connected accounts + Privacy testing data ONLY
    await settingsNav.getByRole('link', { name: 'Privacy' }).click();
    await page.waitForURL('**/settings/privacy');
    await expect(page.getByRole('heading', { level: 1, name: 'Privacy' })).toBeVisible();

    await settingsNav.getByRole('link', { name: 'Accounts' }).click();
    await page.waitForURL('**/settings/account');
    await expect(page.getByRole('heading', { level: 1, name: 'Accounts' })).toBeVisible();
    await expect(page.getByText('Verified')).toBeVisible();

    await settingsNav.getByRole('link', { name: 'Manage subscriptions' }).click();
    await page.waitForURL('**/settings/subscription');
    await expect(page.getByText('Personal Preview').first()).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Invoices' })).toBeVisible();

    await settingsNav.getByRole('link', { name: 'Export / import data' }).click();
    await page.waitForURL('**/settings/data');
    await page.getByRole('button', { name: 'Export JSON' }).click();
    await expect(page.getByText(/Downloaded wikime-export-/i)).toBeVisible();

    // Navigate to /settings overview and toggle Privacy testing data
    await page.goto('/settings');
    await expect(page.getByRole('heading', { name: 'Connected accounts' })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Privacy testing data' })).toBeVisible();
    await expect(page.getByLabel('Display name')).toHaveCount(0);

    const testingSwitch = page.getByRole('switch', {
      name: /share data for testing purposes/i,
    });
    await testingSwitch.click();
    await expect(testingSwitch).toHaveAttribute('aria-checked', 'true');
  });
});
