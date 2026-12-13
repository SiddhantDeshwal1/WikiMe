import { expect, test, type Page } from '@playwright/test';

async function setupDashboardProfileAndSettingsRoutes(page: Page) {
  let userState = {
    id: 'usr_e2e_profile',
    email: 'ada@wikime.dev',
    display_name: 'Ada Lovelace',
    share_testing_data: false,
    privacy_notice_acknowledged: true,
    privacy_notice_acknowledged_at: '2026-12-01T10:00:00Z',
  };

  const workspace = {
    id: 'ws_e2e_1',
    org_id: 'org_e2e_1',
    name: 'Personal',
    role: 'owner',
  };

  const buildDays = (periodDays: number) => {
    const end = new Date('2026-12-13T00:00:00Z');
    const days: Array<{
      date: string;
      count: number;
      prompt_tokens: number;
      completion_tokens: number;
      request_count: number;
    }> = [];
    for (let i = periodDays - 1; i >= 0; i -= 1) {
      const d = new Date(end.getTime() - i * 86_400_000);
      const iso = d.toISOString().slice(0, 10);
      const count = i === 0 ? 2400 : i === 2 ? 1200 : i === 5 ? 600 : i === 10 ? 180 : 0;
      days.push({
        date: iso,
        count,
        prompt_tokens: Math.floor(count * 0.7),
        completion_tokens: Math.ceil(count * 0.3),
        request_count: count > 0 ? 2 : 0,
      });
    }
    const total = days.reduce((sum, item) => sum + item.count, 0);
    return {
      period_days: periodDays,
      start_date: days[0]?.date ?? '2026-12-13',
      end_date: '2026-12-13',
      total_tokens: total,
      prompt_tokens: days.reduce((sum, item) => sum + item.prompt_tokens, 0),
      completion_tokens: days.reduce((sum, item) => sum + item.completion_tokens, 0),
      total_requests: days.reduce((sum, item) => sum + item.request_count, 0),
      active_days: days.filter((item) => item.count > 0).length,
      today_tokens: 2400,
      last_30_days_tokens: total,
      days,
    };
  };

  await page.route('**/api/v1/auth/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;

    if (pathname.endsWith('/refresh') && request.method() === 'POST') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          access_token: 'e2e.profile.jwt',
          token_type: 'bearer',
          expires_in: 900,
          user: userState,
          workspace,
        }),
      });
      return;
    }

    if (pathname.endsWith('/preferences') && request.method() === 'PATCH') {
      const body = request.postDataJSON() as {
        display_name?: string;
        share_testing_data?: boolean;
        acknowledge_privacy_notice?: boolean;
      } | null;

      userState = {
        ...userState,
        display_name:
          typeof body?.display_name === 'string' && body.display_name.trim()
            ? body.display_name.trim()
            : userState.display_name,
        share_testing_data:
          typeof body?.share_testing_data === 'boolean'
            ? body.share_testing_data
            : userState.share_testing_data,
        privacy_notice_acknowledged: true,
      };

      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ user: userState, workspace }),
      });
      return;
    }

    if (pathname.endsWith('/identities') && request.method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          email: userState.email,
          has_password: true,
          enabled_providers: ['google'],
          identities: [],
        }),
      });
      return;
    }

    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ user: userState, workspace }),
    });
  });

  await page.route('**/api/v1/usage/tokens**', async (route) => {
    const url = new URL(route.request().url());
    const daysParam = Number(url.searchParams.get('days') || '365');
    const normalized = Number.isFinite(daysParam) ? daysParam : 365;
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(buildDays(normalized)),
    });
  });

  await page.route('**/api/v1/conversations**', async (route) => {
    await route.fulfill({ json: { items: [] } });
  });
  await page.route('**/api/v1/ingest**', async (route) => {
    await route.fulfill({ json: { items: [] } });
  });
  await page.route('**/api/v1/conflicts**', async (route) => {
    await route.fulfill({ json: { conflicts: [] } });
  });
  await page.route('**/api/v1/dead-reports**', async (route) => {
    await route.fulfill({ json: { items: [] } });
  });
}

test.describe('Profile token heatmap, Settings page & AlertStack E2E', () => {
  test.beforeEach(async ({ page }) => {
    await setupDashboardProfileAndSettingsRoutes(page);
  });

  test('navigates from profile menu to /profile green token heatmap and inspects daily cells', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    await page.getByRole('button', { name: 'User profile menu' }).click();
    await page.getByRole('menuitem', { name: /^profile$/i }).click();
    await page.waitForURL('**/profile');

    await expect(page.getByRole('heading', { name: /ada lovelace/i })).toBeVisible();
    const grid = page.getByRole('grid', { name: /ai chat tokens spent/i });
    await expect(grid).toBeVisible();
    await expect(grid.locator('[data-level="4"]')).toHaveCount(1);

    // Check green RGB color on level-4 cell
    const level4Bg = await grid
      .locator('[data-level="4"]')
      .first()
      .evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(level4Bg).toBe('rgb(57, 211, 83)');

    // Click level-4 cell and check breakdown text
    await grid.locator('[data-level="4"]').first().click();
    await expect(page.getByText(/2,400 tokens/i).first()).toBeVisible();

    // Switch range to 90 days
    await page.getByRole('button', { name: /90d/i }).click();
    await expect(page.getByText(/4,380 tokens/i).first()).toBeVisible();
  });

  test('navigates via sidebar Settings button to /settings, updates info/privacy toggle, and exercises AlertStack', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    await page.getByRole('button', { name: 'Settings' }).click();
    await page.waitForURL('**/settings');

    await expect(page.getByRole('heading', { name: /^settings$/i })).toBeVisible();
    await expect(page.getByText('ada@wikime.dev').first()).toBeVisible();

    const nameInput = page.getByLabel(/display name/i);
    await nameInput.fill('Grace Hopper');
    await page.getByRole('button', { name: /save name/i }).click();
    await expect(page.getByText('Grace Hopper').first()).toBeVisible();

    const shareSwitch = page.getByRole('switch', { name: /share data for testing purposes/i });
    await expect(shareSwitch).toHaveAttribute('aria-checked', 'false');
    await shareSwitch.click();
    await expect(shareSwitch).toHaveAttribute('aria-checked', 'true');

    // Verify initial AlertStack cards & click "Send test alert" to show warning card with matching border-warning
    await expect(
      page.locator('[role="status"]').filter({ hasText: /preferences synced/i }),
    ).toHaveClass(/border-success/);
    const sendTestAlertBtn = page.getByRole('button', { name: /send test alert/i });
    await sendTestAlertBtn.click();
    await sendTestAlertBtn.click();
    await sendTestAlertBtn.click();

    const warningAlert = page
      .locator('[role="alert"]')
      .filter({ hasText: /claim review recommended/i });
    await expect(warningAlert).toBeVisible();
    await expect(warningAlert).toHaveClass(/border-warning/);

    const dismissBtn = page.getByRole('button', { name: 'Dismiss' }).first();
    while ((await page.getByRole('button', { name: 'Dismiss' }).count()) > 0) {
      await dismissBtn.click();
      await page.waitForTimeout(180);
    }
    await expect(page.getByText("You're all caught up.")).toBeVisible();
  });
});
