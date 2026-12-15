import { expect, test, type Page } from '@playwright/test';

const IS_LIVE = process.env.E2E_LIVE === '1';
const TEST_EMAIL = process.env.E2E_TEST_EMAIL || 'owner@wikime.dev';
const TEST_PASSWORD = process.env.E2E_TEST_PASSWORD || 'CorrectHorseBatteryStaple!';

interface MockUser {
  id: string;
  email: string;
  display_name: string;
  share_testing_data?: boolean;
  privacy_notice_acknowledged?: boolean;
  privacy_notice_acknowledged_at?: string | null;
}

interface MockIdentity {
  provider: 'google' | 'github';
  provider_email: string | null;
  connected_at: string;
  can_unlink: boolean;
}

interface MockAuthCapabilities {
  email_signup: { enabled: boolean };
  oauth: {
    google: { enabled: boolean };
    github: { enabled: boolean };
  };
}

const DEFAULT_MOCK_CAPABILITIES: MockAuthCapabilities = {
  email_signup: { enabled: true },
  oauth: {
    google: { enabled: true },
    github: { enabled: true },
  },
};

async function mockAuthCapabilitiesRoute(page: Page, capabilities: MockAuthCapabilities) {
  await page.route('**/api/v1/auth/capabilities', async (route) => {
    if (route.request().method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(capabilities),
      });
      return;
    }
    await route.continue();
  });
}

function buildSessionPayload(userOverrides?: Partial<MockUser>) {
  return {
    access_token: 'e2e.mock.access.jwt',
    token_type: 'bearer',
    expires_in: 900,
    user: {
      id: userOverrides?.id || 'usr_e2e_1',
      email: userOverrides?.email || TEST_EMAIL,
      display_name: userOverrides?.display_name || 'WikiMe Owner',
      share_testing_data: userOverrides?.share_testing_data ?? false,
      privacy_notice_acknowledged: userOverrides?.privacy_notice_acknowledged ?? true,
      privacy_notice_acknowledged_at:
        userOverrides?.privacy_notice_acknowledged_at ?? '2026-12-01T10:00:00Z',
    },
    workspace: {
      id: 'ws_e2e_1',
      org_id: 'org_e2e_1',
      name: 'Personal',
      role: 'owner',
    },
  };
}

async function setupMockAuthRoutes(page: Page, options?: { capabilities?: MockAuthCapabilities }) {
  let hasSession = false;
  let capabilities: MockAuthCapabilities = options?.capabilities ?? DEFAULT_MOCK_CAPABILITIES;
  let currentUser: MockUser = {
    id: 'usr_e2e_1',
    email: TEST_EMAIL,
    display_name: 'WikiMe Owner',
  };
  let hasPassword = false;
  let connectedIdentities: MockIdentity[] = [
    {
      provider: 'google',
      provider_email: 'owner.google@gmail.com',
      connected_at: '2026-12-01T10:00:00Z',
      can_unlink: true,
    },
    {
      provider: 'github',
      provider_email: 'owner-gh@users.noreply.github.com',
      connected_at: '2026-12-01T10:05:00Z',
      can_unlink: true,
    },
  ];

  const recomputeCanUnlink = (items: MockIdentity[]): MockIdentity[] => {
    const activeCount = items.length + (hasPassword ? 1 : 0);
    return items.map((item) => ({
      ...item,
      can_unlink: activeCount > 1,
    }));
  };

  await page.route('**/api/v1/auth/**', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const pathname = url.pathname;

    if (pathname.endsWith('/capabilities') && request.method() === 'GET') {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(capabilities),
      });
      return;
    }

    if (pathname.endsWith('/login') && request.method() === 'POST') {
      const body = request.postDataJSON() as { email?: string; password?: string } | null;
      const email = body?.email?.trim().toLowerCase();
      const password = body?.password;

      if (email === 'locked@wikime.dev') {
        await route.fulfill({
          status: 423,
          contentType: 'application/json',
          headers: { 'Retry-After': '90' },
          body: JSON.stringify({ detail: 'Account temporarily locked.' }),
        });
        return;
      }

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
        currentUser = {
          id: 'usr_e2e_1',
          email: TEST_EMAIL,
          display_name: 'WikiMe Owner',
        };
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(buildSessionPayload(currentUser)),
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

    if (pathname.endsWith('/signup/start') && request.method() === 'POST') {
      const body = request.postDataJSON() as {
        display_name?: string;
        email?: string;
        password?: string;
      } | null;
      const email = body?.email?.trim() || 'newuser@wikime.dev';
      const displayName = body?.display_name?.trim() || 'New User';

      currentUser = {
        id: 'usr_e2e_signup',
        email,
        display_name: displayName,
        share_testing_data: false,
        privacy_notice_acknowledged: false,
        privacy_notice_acknowledged_at: null,
      };
      hasPassword = true;

      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'verification_required',
          email,
          expires_in: 600,
          resend_cooldown_seconds: 1,
        }),
      });
      return;
    }

    if (pathname.endsWith('/signup/resend') && request.method() === 'POST') {
      const body = request.postDataJSON() as { email?: string } | null;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          status: 'verification_required',
          email: body?.email || currentUser.email,
          expires_in: 600,
          resend_cooldown_seconds: 60,
        }),
      });
      return;
    }

    if (pathname.endsWith('/signup/verify') && request.method() === 'POST') {
      const body = request.postDataJSON() as { email?: string; code?: string } | null;
      if (body?.code === '123456') {
        hasSession = true;
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(buildSessionPayload(currentUser)),
        });
      } else {
        await route.fulfill({
          status: 400,
          contentType: 'application/json',
          body: JSON.stringify({
            detail: {
              code: 'OTP_INVALID',
              message: 'Invalid verification code.',
              attempts_remaining: 4,
            },
          }),
        });
      }
      return;
    }

    if (pathname.endsWith('/oauth/exchange') && request.method() === 'POST') {
      const body = request.postDataJSON() as { code?: string } | null;
      if (body?.code === 'valid-oauth-code' || body?.code === 'valid-link-code') {
        hasSession = true;
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(buildSessionPayload(currentUser)),
        });
      } else {
        await route.fulfill({
          status: 400,
          contentType: 'application/json',
          body: JSON.stringify({
            detail: {
              code: 'INVALID_EXCHANGE_CODE',
              message: 'This sign-in session expired or is no longer valid.',
            },
          }),
        });
      }
      return;
    }

    if (pathname.endsWith('/identities') && request.method() === 'GET') {
      if (!hasSession) {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Unauthorized' }),
        });
        return;
      }

      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          email: currentUser.email,
          has_password: hasPassword,
          enabled_providers: ['google', 'github'],
          identities: recomputeCanUnlink(connectedIdentities),
        }),
      });
      return;
    }

    const linkMatch = pathname.match(/\/oauth\/(google|github)\/link\/start$/);
    if (linkMatch && request.method() === 'POST') {
      if (!hasSession) {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Unauthorized' }),
        });
        return;
      }
      const provider = linkMatch[1] as 'google' | 'github';
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          authorization_url: `/auth/callback?code=valid-link-code&provider=${provider}&intent=link`,
        }),
      });
      return;
    }

    const unlinkMatch = pathname.match(/\/identities\/(google|github)$/);
    if (unlinkMatch && request.method() === 'DELETE') {
      if (!hasSession) {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Unauthorized' }),
        });
        return;
      }
      const provider = unlinkMatch[1] as 'google' | 'github';
      connectedIdentities = recomputeCanUnlink(
        connectedIdentities.filter((item) => item.provider !== provider),
      );
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          email: currentUser.email,
          has_password: hasPassword,
          enabled_providers: ['google', 'github'],
          identities: connectedIdentities,
        }),
      });
      return;
    }

    if (pathname.endsWith('/refresh') && request.method() === 'POST') {
      if (hasSession) {
        await route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify(buildSessionPayload(currentUser)),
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

    if (pathname.endsWith('/preferences') && request.method() === 'PATCH') {
      if (!hasSession) {
        await route.fulfill({
          status: 401,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'Unauthorized' }),
        });
        return;
      }

      const body = request.postDataJSON() as {
        display_name?: string;
        share_testing_data?: boolean;
        acknowledge_privacy_notice?: boolean;
      } | null;

      const acknowledged =
        Boolean(body?.acknowledge_privacy_notice) ||
        Boolean(currentUser.privacy_notice_acknowledged);

      currentUser = {
        ...currentUser,
        display_name:
          typeof body?.display_name === 'string' && body.display_name.trim()
            ? body.display_name.trim()
            : currentUser.display_name,
        share_testing_data:
          typeof body?.share_testing_data === 'boolean'
            ? body.share_testing_data
            : currentUser.share_testing_data,
        privacy_notice_acknowledged: acknowledged,
        privacy_notice_acknowledged_at: acknowledged
          ? currentUser.privacy_notice_acknowledged_at || '2026-12-13T10:00:00Z'
          : null,
      };

      const session = buildSessionPayload(currentUser);
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ user: session.user, workspace: session.workspace }),
      });
      return;
    }

    if (pathname.endsWith('/me') && request.method() === 'GET') {
      if (hasSession) {
        const session = buildSessionPayload(currentUser);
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
    setCapabilities: (next: MockAuthCapabilities) => {
      capabilities = next;
    },
  };
}

test.describe('Authentication E2E Flows', () => {
  test.beforeEach(async ({ page }) => {
    if (!IS_LIVE) {
      await setupMockAuthRoutes(page);
    }
  });

  const AUTH_VIEWPORTS = [
    { width: 375, height: 560 },
    { width: 390, height: 844 },
    { width: 1280, height: 800 },
  ] as const;

  async function expectAuthCardAndControlsLayout(
    page: Page,
    viewport: { width: number; height: number },
    controls: ReturnType<Page['locator']>[],
  ) {
    await expect(page.locator('.wm-auth')).toHaveCSS('background-color', 'rgb(0, 0, 0)');
    await expect(page.getByTestId('auth-dot-background')).toHaveCSS(
      'background-color',
      'rgb(0, 0, 0)',
    );

    const card = page.locator('.wm-auth-card-in');
    await expect(card).toBeVisible();
    await expect(card).toHaveCSS('background-color', 'rgb(18, 18, 18)');
    const cardBox = await card.boundingBox();
    expect(cardBox).not.toBeNull();
    expect(cardBox!.width).toBeLessThanOrEqual(400);

    for (const control of controls) {
      await expect(control).toBeVisible();
      const box = await control.boundingBox();
      expect(box).not.toBeNull();
      expect(box!.height).toBeGreaterThanOrEqual(43.9);
    }

    const backLink = page.getByRole('link', { name: /back to wikime/i });
    await expect(backLink).toBeVisible();
    await expect(backLink).toHaveAttribute('href', '/');
    await expect(page.locator('a[href="#"]')).toHaveCount(0);
    await expect(page.getByText(/vercel/i)).toHaveCount(0);
    await expect(page.getByText(/terms of service|privacy policy/i)).toHaveCount(0);

    const hasOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
    );
    expect(hasOverflow).toBe(false);

    if (viewport.height <= 560) {
      const canScrollVertically = await page.evaluate(() => {
        const scroller = document.scrollingElement || document.documentElement;
        return scroller.scrollHeight > scroller.clientHeight;
      });
      expect(canScrollVertically).toBe(true);
      await backLink.scrollIntoViewIfNeeded();
      const scrollY = await page.evaluate(
        () => window.scrollY || document.documentElement.scrollTop,
      );
      expect(scrollY).toBeGreaterThan(0);
      await expect(backLink).toBeInViewport();
    }
  }

  test('renders responsive login layout with social auth and signup link without horizontal overflow on mobile and desktop', async ({
    page,
  }) => {
    for (const viewport of AUTH_VIEWPORTS) {
      await page.setViewportSize(viewport);
      await page.goto('/login');

      const loginHeading = page.getByRole('heading', { name: /welcome back to wikime/i });
      await expect(loginHeading).toBeVisible();
      await expect(loginHeading).toHaveText('Welcome back to WikiMe');

      const googleButton = page.getByRole('button', { name: /continue with google/i });
      const emailInput = page.getByLabel(/^email$/i);
      const passwordInput = page.getByLabel(/^password$/i);
      const passwordToggle = page.getByRole('button', { name: /show password/i });
      const submitButton = page.getByRole('button', { name: /^sign in$/i });
      const backLink = page.getByRole('link', { name: /back to wikime/i });

      await expect(page.getByRole('button', { name: /continue with github/i })).toHaveCount(0);
      await expect(page.getByText(/continue as guest/i)).toHaveCount(0);

      const createAccountLink = page.getByRole('link', { name: /create an account/i });
      await expect(createAccountLink).toBeVisible();
      await expect(createAccountLink).toHaveAttribute('href', '/signup');

      await expectAuthCardAndControlsLayout(page, viewport, [
        emailInput,
        passwordInput,
        passwordToggle,
        submitButton,
        googleButton,
        backLink,
      ]);
    }
  });

  test('renders responsive signup layout on mobile and desktop and navigates between /login and /signup', async ({
    page,
  }) => {
    for (const viewport of AUTH_VIEWPORTS) {
      await page.setViewportSize(viewport);
      await page.goto('/signup');

      await expect(
        page.getByRole('heading', { name: /create your wikime account/i }),
      ).toBeVisible();
      await expect(page.getByRole('button', { name: /continue with github/i })).toHaveCount(0);

      const displayNameInput = page.getByLabel(/display name/i);
      const emailInput = page.getByLabel(/^email$/i);
      const passwordInput = page.getByLabel(/^password$/i);
      const passwordToggle = page.getByRole('button', { name: /show password/i });
      const submitButton = page.getByRole('button', { name: /create account/i });
      const googleButton = page.getByRole('button', { name: /continue with google/i });
      const backLink = page.getByRole('link', { name: /back to wikime/i });

      await expectAuthCardAndControlsLayout(page, viewport, [
        displayNameInput,
        emailInput,
        passwordInput,
        passwordToggle,
        submitButton,
        googleButton,
        backLink,
      ]);
    }

    await page.getByRole('link', { name: /^sign in$/i }).click();
    await page.waitForURL('**/login');
    const loginHeading = page.getByRole('heading', { name: /welcome back to wikime/i });
    await expect(loginHeading).toBeVisible();
    await expect(loginHeading).toHaveText('Welcome back to WikiMe');

    await page.getByRole('link', { name: /create an account/i }).click();
    await page.waitForURL('**/signup');
    await expect(page.getByRole('heading', { name: /create your wikime account/i })).toBeVisible();
  });

  test('keeps AuthDotBackground canvas mounted across client-side /login and /signup navigation', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/login');

    const taggedCanvas = await page.evaluate(() => {
      const canvas = document.querySelector('[data-testid="auth-dot-background"] canvas');
      (window as unknown as { __authCanvas?: Element | null }).__authCanvas = canvas;
      return Boolean(canvas);
    });
    expect(taggedCanvas).toBe(true);

    await page.getByRole('link', { name: /create an account/i }).click();
    await page.waitForURL('**/signup');
    await expect(page.getByRole('heading', { name: /create your wikime account/i })).toBeVisible();

    const sameCanvasOnSignup = await page.evaluate(
      () =>
        (window as unknown as { __authCanvas?: Element | null }).__authCanvas ===
        document.querySelector('[data-testid="auth-dot-background"] canvas'),
    );
    expect(sameCanvasOnSignup).toBe(true);

    await page.getByRole('link', { name: /^sign in$/i }).click();
    await page.waitForURL('**/login');
    await expect(page.getByRole('heading', { name: /welcome back to wikime/i })).toBeVisible();

    const sameCanvasBackOnLogin = await page.evaluate(
      () =>
        (window as unknown as { __authCanvas?: Element | null }).__authCanvas ===
        document.querySelector('[data-testid="auth-dot-background"] canvas'),
    );
    expect(sameCanvasBackOnLogin).toBe(true);
  });

  test('redirects unauthenticated visitors on /chat to /login', async ({ page }) => {
    await page.goto('/chat');
    await page.waitForURL('**/login');
    const loginHeading = page.getByRole('heading', { name: /welcome back to wikime/i });
    await expect(loginHeading).toBeVisible();
    await expect(loginHeading).toHaveText('Welcome back to WikiMe');
  });

  test('validates fields with first invalid focus, toggles password visibility, and surfaces 401, 423, 429, and network alerts', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/login');

    const formAlert = page.locator('#login-form-error');
    const emailInput = page.locator('#email');
    const passwordInput = page.locator('#password');
    const signInButton = page.getByRole('button', { name: /^sign in$/i });

    await signInButton.click();
    await expect(formAlert).toHaveAttribute('role', 'alert');
    await expect(formAlert).toContainText('Email is required.');
    await expect(emailInput).toBeFocused();

    await emailInput.fill(TEST_EMAIL);
    await signInButton.click();
    await expect(formAlert).toContainText('Password is required.');
    await expect(passwordInput).toBeFocused();

    await passwordInput.fill('wrong-secret-password');

    const toggleButton = page.getByRole('button', { name: /show password/i });
    await toggleButton.click();
    await expect(passwordInput).toHaveAttribute('type', 'text');
    await expect(page.getByRole('button', { name: /hide password/i })).toBeVisible();

    await signInButton.click();
    await expect(formAlert).toContainText('Invalid email or password.');

    if (!IS_LIVE) {
      await emailInput.fill('locked@wikime.dev');
      await passwordInput.fill('wrong-secret-password');
      await signInButton.click();
      await expect(formAlert).toHaveAttribute('role', 'alert');
      await expect(formAlert).toContainText(
        /account temporarily locked due to too many failed sign-in attempts/i,
      );
      await expect(formAlert).toContainText(/1 minute and 30 seconds/i);

      await emailInput.fill('ratelimited@wikime.dev');
      await passwordInput.fill('wrong-secret-password');
      await signInButton.click();
      await expect(formAlert).toContainText(/too many sign-in attempts/i);

      await page.route('**/api/v1/auth/login', async (route) => {
        if (route.request().method() === 'POST') {
          await route.abort('failed');
          return;
        }
        await route.continue();
      });

      await emailInput.fill(TEST_EMAIL);
      await passwordInput.fill(TEST_PASSWORD);
      await signInButton.click();
      await expect(formAlert).toHaveAttribute('role', 'alert');
      await expect(formAlert).toContainText(
        'Unable to reach the authentication service. Please check your connection and try again.',
      );
    }
  });

  test('renders cleanly under prefers-reduced-motion with static canvas and accessible focus', async ({
    page,
  }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/login');

    const loginHeading = page.getByRole('heading', { name: /welcome back to wikime/i });
    await expect(loginHeading).toBeVisible();
    await expect(loginHeading).toHaveText('Welcome back to WikiMe');

    const dotBg = page.getByTestId('auth-dot-background');
    await expect(dotBg).toBeVisible();
    await expect(dotBg).not.toHaveAttribute('data-canvas-fallback', 'true');

    const snapshotBefore = await page.evaluate(() => {
      const canvas = document.querySelector(
        '[data-testid="auth-dot-background"] canvas',
      ) as HTMLCanvasElement | null;
      return canvas && canvas.width > 0 && canvas.height > 0 ? canvas.toDataURL() : null;
    });
    expect(snapshotBefore).not.toBeNull();

    await page.waitForTimeout(150);

    const snapshotAfter = await page.evaluate(() => {
      const canvas = document.querySelector(
        '[data-testid="auth-dot-background"] canvas',
      ) as HTMLCanvasElement | null;
      return canvas ? canvas.toDataURL() : null;
    });
    expect(snapshotAfter).toBe(snapshotBefore);

    const emailInput = page.locator('#email');
    await emailInput.focus();
    await expect(emailInput).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(page.locator('#password')).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(page.getByRole('button', { name: /show password/i })).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(page.getByRole('button', { name: /^sign in$/i })).toBeFocused();
  });

  test('activates dot background CSS fallback when 2D canvas context is unavailable', async ({
    page,
  }) => {
    await page.addInitScript(() => {
      HTMLCanvasElement.prototype.getContext = (() =>
        null) as unknown as typeof HTMLCanvasElement.prototype.getContext;
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/login');

    const dotBg = page.getByTestId('auth-dot-background');
    await expect(dotBg).toHaveAttribute('data-canvas-fallback', 'true');
    await expect(dotBg).toHaveClass(/wm-auth-dot-fallback/);

    const loginHeading = page.getByRole('heading', { name: /welcome back to wikime/i });
    await expect(loginHeading).toBeVisible();
    await expect(loginHeading).toHaveText('Welcome back to WikiMe');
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
    await page.getByRole('menuitem', { name: /signout/i }).click();
    const logoutResponse = await logoutPromise;
    expect(logoutResponse.status()).toBe(200);

    await page.waitForURL('**/login');

    // Protected route should now redirect back to /login
    await page.goto('/chat');
    await page.waitForURL('**/login');
  });

  test('completes full email signup with 6-slot OTP paste, resend, wrong code recovery, and reload persistence', async ({
    page,
  }) => {
    test.skip(IS_LIVE, 'Uses mocked signup/OTP endpoints');

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/signup');

    await page.getByLabel(/display name/i).fill('Ada Lovelace');
    await page.getByLabel(/^email$/i).fill('ada@wikime.dev');
    await page.getByLabel(/^password$/i).fill('StrongPassphrase123!');
    await page.getByRole('button', { name: /create account/i }).click();

    const otpHeading = page.getByRole('heading', { name: /check your email/i });
    await expect(otpHeading).toBeVisible();
    await expect(otpHeading).toHaveText('Check your email');
    await expect(
      page.getByText('Enter the verification code sent to your email address.'),
    ).toBeVisible();

    const slot1 = page.getByLabel('Digit 1 of 6');
    await slot1.evaluate((el) => {
      const dt = new DataTransfer();
      dt.setData('text/plain', '000000');
      el.dispatchEvent(
        new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }),
      );
    });
    await expect(page.getByLabel('Digit 6 of 6')).toHaveValue('0');

    // Wrong code displays inline error with attempts remaining
    await page.getByRole('button', { name: /verify email/i }).click();
    const otpAlert = page.locator('#otp-verification-error');
    await expect(otpAlert).toContainText('Invalid verification code.');
    await expect(otpAlert).toContainText('4 attempts remaining.');

    // Wait for short mock cooldown and resend code
    const resendButton = page.getByRole('button', { name: /resend code/i });
    await expect(resendButton).toBeEnabled({ timeout: 5000 });
    await resendButton.click();
    await expect(page.getByRole('status')).toContainText('Sent a new 6-digit code.');
    await expect(slot1).toHaveValue('');

    // Paste valid code and complete signup -> /chat
    await slot1.evaluate((el) => {
      const dt = new DataTransfer();
      dt.setData('text/plain', '123456');
      el.dispatchEvent(
        new ClipboardEvent('paste', { clipboardData: dt, bubbles: true, cancelable: true }),
      );
    });
    await page.getByRole('button', { name: /verify email/i }).click();

    await page.waitForURL('**/chat');

    // Newly provisioned user sees post-signup ModalCard ("We value your privacy")
    const privacyDialog = page.getByRole('dialog', { name: /we value your privacy/i });
    await expect(privacyDialog).toBeVisible();
    const dialogBox = await privacyDialog.boundingBox();
    expect(dialogBox).not.toBeNull();
    expect(dialogBox!.width).toBeGreaterThanOrEqual(520);
    expect(dialogBox!.width).toBeLessThanOrEqual(720);
    const viewport = page.viewportSize();
    if (viewport) {
      expect(dialogBox!.height).toBeLessThanOrEqual(viewport.height);
    }
    const testingCheckbox = privacyDialog.getByRole('checkbox', {
      name: /share data for testing purposes/i,
    });
    await expect(testingCheckbox).not.toBeChecked();
    await testingCheckbox.check();
    await expect(testingCheckbox).toBeChecked();

    const savePrefsPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/auth/preferences') && res.request().method() === 'PATCH',
    );
    await privacyDialog.getByRole('button', { name: /^continue$/i }).click();
    const savePrefsResponse = await savePrefsPromise;
    expect(savePrefsResponse.status()).toBe(200);
    await expect(privacyDialog).toBeHidden();

    const avatarTrigger = page.getByRole('button', { name: 'User profile menu' });
    await expect(avatarTrigger).toBeVisible();

    // Reloading /chat persists session via POST /api/v1/auth/refresh and does not re-open onboarding modal
    const refreshPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/auth/refresh') && res.request().method() === 'POST',
    );
    await page.reload();
    const refreshResponse = await refreshPromise;
    expect(refreshResponse.status()).toBe(200);
    await expect(page).toHaveURL(/\/chat/);
    await expect(avatarTrigger).toBeVisible();
    await expect(page.getByRole('dialog', { name: /we value your privacy/i })).toHaveCount(0);
  });

  test('handles OAuth callback success with reload persistence and email_collision error recovery', async ({
    page,
  }) => {
    test.skip(IS_LIVE, 'Uses mocked OAuth callback endpoints');

    await page.setViewportSize({ width: 1280, height: 800 });

    // Error callback: email_collision -> recovery UI -> /login
    await page.goto('/auth/callback?error=email_collision&provider=google');
    await expect(page.getByRole('heading', { name: /account already exists/i })).toBeVisible();
    await expect(
      page.getByRole('alert').filter({ hasText: /Google is not connected/i }),
    ).toBeVisible();
    await page.getByRole('link', { name: /sign in with existing account/i }).click();
    await page.waitForURL('**/login');

    // Success callback: /auth/callback?code=... -> /chat -> persists across reload
    await page.goto('/auth/callback?code=valid-oauth-code&provider=google&intent=authenticate');
    await page.waitForURL('**/chat');

    const avatarTrigger = page.getByRole('button', { name: 'User profile menu' });
    await expect(avatarTrigger).toBeVisible();

    const refreshPromise = page.waitForResponse(
      (res) => res.url().includes('/api/v1/auth/refresh') && res.request().method() === 'POST',
    );
    await page.reload();
    const refreshResponse = await refreshPromise;
    expect(refreshResponse.status()).toBe(200);
    await expect(page).toHaveURL(/\/chat/);
    await expect(avatarTrigger).toBeVisible();
  });

  test('manages connected accounts from profile menu with confirmed unlink, last-method guard, and link flow', async ({
    page,
  }) => {
    test.skip(IS_LIVE, 'Uses mocked connected accounts endpoints');

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/auth/callback?code=valid-oauth-code&provider=google&intent=authenticate');
    await page.waitForURL('**/chat');

    // Verify the last-method guard with Google as the only active identity.
    const onlyGoogleHandler = async (route: import('@playwright/test').Route) => {
      await route.fulfill({
        json: {
          email: TEST_EMAIL,
          has_password: false,
          enabled_providers: ['google'],
          identities: [
            {
              provider: 'google',
              provider_email: 'owner.google@gmail.com',
              connected_at: '2026-12-01T10:00:00Z',
              can_unlink: false,
            },
          ],
        },
      });
    };
    await page.route('**/api/v1/auth/identities', onlyGoogleHandler);
    await page.getByRole('button', { name: 'User profile menu' }).click();
    await page.getByRole('menuitem', { name: /account settings/i }).click();
    await page.waitForURL('**/settings');

    const settingsConnected = page.getByRole('region', { name: 'Connected accounts' });
    await expect(
      settingsConnected.getByRole('heading', { name: 'Connected accounts' }),
    ).toBeVisible();
    await expect(settingsConnected.getByText('owner.google@gmail.com')).toBeVisible();
    await expect(settingsConnected.getByText('owner-gh@users.noreply.github.com')).toHaveCount(0);
    await expect(
      settingsConnected.getByRole('button', { name: 'Disconnect Google' }),
    ).toBeDisabled();
    await expect(
      settingsConnected.getByText(
        'Only active sign-in method — connect another account before disconnecting.',
      ),
    ).toBeVisible();

    // Remove the single-method override so default mock fixture (has_password: true, can_unlink: true) loads fresh.
    await page.unroute('**/api/v1/auth/identities', onlyGoogleHandler);
    await page.reload();
    await page.waitForURL('**/settings');

    // The default fixture also has a legacy GitHub identity, hidden by the current UI.
    await settingsConnected.getByRole('button', { name: 'Disconnect Google' }).click();
    await expect(settingsConnected.getByText('Disconnect Google from your account?')).toBeVisible();
    await settingsConnected.getByRole('button', { name: 'Confirm disconnect Google' }).click();

    await expect(settingsConnected.getByRole('status')).toContainText('Disconnected Google.');
    await expect(settingsConnected.getByRole('button', { name: 'Disconnect GitHub' })).toHaveCount(
      0,
    );

    // Link trigger on Google navigates through callback back to /chat
    const linkStartPromise = page.waitForResponse(
      (res) =>
        res.url().includes('/api/v1/auth/oauth/google/link/start') &&
        res.request().method() === 'POST',
    );
    await settingsConnected.getByRole('button', { name: 'Connect Google' }).click();
    const linkStartResponse = await linkStartPromise;
    expect(linkStartResponse.status()).toBe(200);

    await page.waitForURL('**/chat**');
    await expect(page.getByRole('button', { name: 'User profile menu' })).toBeVisible();
  });

  test('renders public / cleanly on desktop and mobile (375x812) with zero overflow and keyboard focusability', async ({
    page,
  }) => {
    for (const viewport of [
      { width: 375, height: 812 },
      { width: 1280, height: 800 },
    ]) {
      await page.setViewportSize(viewport);
      await page.goto('/');

      await expect(
        page.getByRole('heading', {
          level: 1,
          name: /your second brain,\s*ready when you are\./i,
        }),
      ).toBeVisible();
      await expect(
        page.getByRole('heading', { level: 3, name: 'Capture', exact: true }),
      ).toBeVisible();
      await expect(
        page.getByRole('heading', { level: 3, name: 'Review', exact: true }),
      ).toBeVisible();
      await expect(
        page.getByRole('heading', { level: 3, name: 'Recall', exact: true }),
      ).toBeVisible();
      await expect(page.getByText('Illustrative workspace previews.')).toBeVisible();

      const header = page.getByRole('banner');
      await expect(header.getByRole('link', { name: 'Try WikiMe' })).toHaveAttribute(
        'href',
        '/login',
      );
      await expect(header.getByRole('link', { name: 'Sign in' })).toHaveCount(0);
      await expect(
        page.getByRole('main').getByRole('link', { name: 'Get started', exact: true }),
      ).toHaveCount(0);
      await expect(
        page
          .getByRole('main')
          .getByRole('link', { name: 'Start your knowledge library', exact: true }),
      ).toHaveAttribute('href', '/signup');
      await expect(page.getByRole('link', { name: /open wikime/i })).toHaveCount(0);

      const hasOverflow = await page.evaluate(
        () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
      );
      expect(hasOverflow).toBe(false);
    }

    // Keyboard focusability across header links at desktop width
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/');
    const header = page.getByRole('banner');
    const brandLink = header.getByRole('link', { name: 'WikiMe', exact: true });
    await brandLink.focus();
    await expect(brandLink).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(header.getByRole('link', { name: 'Features' })).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(header.getByRole('link', { name: 'How it works' })).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(header.getByRole('link', { name: 'Sources' })).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(header.getByRole('link', { name: 'Pricing' })).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(header.getByRole('link', { name: 'Try WikiMe' })).toBeFocused();
  });

  test('keeps signed-in user on / and shows Try WikiMe in header linking to /chat', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/login');

    await page.getByLabel(/email/i).fill(TEST_EMAIL);
    await page.getByLabel(/^password$/i).fill(TEST_PASSWORD);
    await page.getByRole('button', { name: /sign in/i }).click();
    await page.waitForURL('**/chat');

    await page.goto('/');
    await expect(page).toHaveURL(/\/$/);

    const headerCta = page.getByRole('banner').getByRole('link', { name: 'Try WikiMe' });
    await expect(headerCta).toBeVisible();
    await expect(headerCta).toHaveAttribute('href', '/chat');
    await expect(
      page.getByRole('banner').getByRole('link', { name: /sign in|open wikime|get started/i }),
    ).toHaveCount(0);

    await headerCta.click();
    await page.waitForURL('**/chat');
    await expect(page.getByRole('button', { name: 'User profile menu' })).toBeVisible();
  });

  test('gates disabled OAuth providers and email signup from /api/v1/auth/capabilities', async ({
    page,
  }) => {
    test.skip(IS_LIVE, 'Uses mocked auth capabilities endpoint');

    await mockAuthCapabilitiesRoute(page, {
      email_signup: { enabled: false },
      oauth: {
        google: { enabled: false },
        github: { enabled: true },
      },
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/login');

    await expect(page.getByRole('button', { name: /continue with google/i })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /continue with github/i })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /^sign in$/i })).toBeEnabled();

    await page.goto('/signup');

    await expect(page.getByRole('button', { name: /continue with google/i })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /continue with github/i })).toHaveCount(0);
    await expect(page.getByRole('status')).toContainText(
      'Email sign-up is not enabled in this environment.',
    );
    await expect(page.getByLabel(/display name/i)).toBeDisabled();
    await expect(page.getByLabel(/^email$/i)).toBeDisabled();
    await expect(page.getByLabel(/^password$/i)).toBeDisabled();
    await expect(page.getByRole('button', { name: /create account/i })).toBeDisabled();
  });
});
