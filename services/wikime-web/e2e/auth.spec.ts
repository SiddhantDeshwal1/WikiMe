import { expect, test, type Page } from '@playwright/test';

const IS_LIVE = process.env.E2E_LIVE === '1';
const TEST_EMAIL = process.env.E2E_TEST_EMAIL || 'owner@wikime.dev';
const TEST_PASSWORD = process.env.E2E_TEST_PASSWORD || 'CorrectHorseBatteryStaple!';

function buildSessionPayload() {
  return {
    access_token: 'e2e.mock.access.jwt',
    token_type: 'bearer',
    expires_in: 900,
    user: {
      id: 'usr_e2e_1',
      email: TEST_EMAIL,
      display_name: 'WikiMe Owner',
    },
    workspace: {
      id: 'ws_e2e_1',
      org_id: 'org_e2e_1',
      name: 'Personal',
      role: 'owner',
    },
  };
}

async function setupMockAuthRoutes(page: Page) {
  let hasSession = false;

  await page.route('**/api/v1/auth/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;

    if (pathname.endsWith('/login') && request.method() === 'POST') {
      const body = request.postDataJSON() as { email?: string; password?: string } | null;
      const email = body?.email?.trim().toLowerCase();
      const password = body?.password;

      if (email === 'ratelimited@wikime.dev') {
        await route.fulfill({
          status: 429,
          contentType: 'application/json',
          headers: { 'Retry-After': '60' },
          body: JSON.stringify({ detail: 'Too many failed login attempts.' }),
        });
        return;
      }

      if (email === TEST_EMAIL.toLowerCase() && password === TEST_PASSWORD) {
        hasSession = true;
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(buildSessionPayload()),
        });
        return;
      }

      await route.fulfill({
        status: 401,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Invalid email or password.' }),
      });
      return;
    }

    if (pathname.endsWith('/refresh') && request.method() === 'POST') {
      if (hasSession) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(buildSessionPayload()),
        });
      } else {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Invalid refresh session.' }),
        });
      }
      return;
    }

    if (pathname.endsWith('/logout') && request.method() === 'POST') {
      hasSession = false;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ status: 'ok' }),
      });
      return;
    }

    if (pathname.endsWith('/me') && request.method() === 'GET') {
      if (hasSession) {
        const session = buildSessionPayload();
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ user: session.user, workspace: session.workspace }),
        });
      } else {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Unauthorized' }),
        });
      }
      return;
    }

    await route.continue();
  });

  return {
    setAuthenticated: (value: boolean) => {
      hasSession = value;
    },
  };
}

test.describe('Authentication E2E Flows', () => {
  test.beforeEach(async ({ page }) => {
    if (!IS_LIVE) {
      await setupMockAuthRoutes(page);
    }
  });

  test('renders responsive login layout without horizontal overflow on mobile and desktop', async ({
    page,
  }) => {
    for (const viewport of [
      { width: 390, height: 844 },
      { width: 1280, height: 800 },
    ]) {
      await page.setViewportSize(viewport);
      await page.goto('/login');

      await expect(page.getByRole('heading', { name: /sign in to wikime/i })).toBeVisible();
      await expect(page.getByLabel(/email/i)).toBeVisible();
      await expect(page.getByLabel(/^password$/i)).toBeVisible();
      await expect(page.getByRole('button', { name: /sign in/i })).toBeVisible();
      await expect(page.getByText(/continue as guest/i)).toHaveCount(0);
      await expect(page.getByRole('link', { name: /sign up/i })).toHaveCount(0);

      const hasOverflow = await page.evaluate(
        () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
      );
      expect(hasOverflow).toBe(false);
    }
  });

  test('redirects unauthenticated visitors on /chat to /login', async ({ page }) => {
    await page.goto('/chat');
    await page.waitForURL('**/login');
    await expect(page.getByRole('heading', { name: /sign in to wikime/i })).toBeVisible();
  });

  test('validates fields, toggles password visibility, and surfaces generic 401 & 429 alerts', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/login');

    const formAlert = page.locator('#login-form-error');

    await page.getByRole('button', { name: /sign in/i }).click();
    await expect(formAlert).toHaveAttribute('role', 'alert');
    await expect(formAlert).toContainText('Email is required.');

    const emailInput = page.getByLabel(/email/i);
    const passwordInput = page.getByLabel(/^password$/i);

    await emailInput.fill(TEST_EMAIL);
    await passwordInput.fill('wrong-secret-password');

    const toggleButton = page.getByRole('button', { name: /show password/i });
    await toggleButton.click();
    await expect(passwordInput).toHaveAttribute('type', 'text');
    await expect(page.getByRole('button', { name: /hide password/i })).toBeVisible();

    await page.getByRole('button', { name: /sign in/i }).click();
    await expect(formAlert).toContainText('Invalid email or password.');

    if (!IS_LIVE) {
      await emailInput.fill('ratelimited@wikime.dev');
      await passwordInput.fill('wrong-secret-password');
      await page.getByRole('button', { name: /sign in/i }).click();
      await expect(formAlert).toContainText(/too many sign-in attempts/i);
    }
  });

  test('supports keyboard sign-in -> /chat, persists across reload via refresh, and logs out', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/login');

    const emailInput = page.getByLabel(/email/i);
    await emailInput.focus();
    await page.keyboard.type(TEST_EMAIL);
    await page.keyboard.press('Tab');
    await expect(page.getByLabel(/^password$/i)).toBeFocused();
    await page.keyboard.type(TEST_PASSWORD);
    await page.keyboard.press('Enter');

    await page.waitForURL('**/chat');
    const avatarTrigger = page.getByRole('button', { name: 'User profile menu' });
    await expect(avatarTrigger).toBeVisible();

    // Reloading /chat triggers POST /api/v1/auth/refresh and preserves session
    const refreshPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/auth/refresh') && res.request().method() === 'POST',
    );
    await page.reload();
    const refreshResponse = await refreshPromise;
    expect(refreshResponse.status()).toBe(200);
    await expect(page).toHaveURL(/\/chat/);
    await expect(avatarTrigger).toBeVisible();

    // Open profile menu, verify dynamic identity, and log out
    await avatarTrigger.click();
    await expect(page.getByText(TEST_EMAIL)).toBeVisible();

    const logoutPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/auth/logout') && res.request().method() === 'POST',
    );
    await page.getByRole('menuitem', { name: /log out/i }).click();
    const logoutResponse = await logoutPromise;
    expect(logoutResponse.status()).toBe(200);

    await page.waitForURL('**/login');

    // Protected route should now redirect back to /login
    await page.goto('/chat');
    await page.waitForURL('**/login');
  });
});
