import { expect, test } from '@playwright/test';

const MISSING_CODE = '404';
const MISSING_HEADING = "Look like you're lost";
const MISSING_SUBTEXT = 'the page you are looking for not available!';
const HOME_CTA = 'Go to Home';

test.describe('404 Not Found Page', () => {
  test('returns HTTP 404 unauthenticated, loads local caveman GIF without external CDN, and navigates home', async ({
    page,
  }) => {
    const externalCdnRequests: string[] = [];
    const cavemanAssetStatuses: number[] = [];

    page.on('request', (request) => {
      const url = request.url();
      if (url.includes('cdn.dribbble.com') || url.includes('cdn.21st.dev')) {
        externalCdnRequests.push(url);
      }
    });

    page.on('response', (response) => {
      const url = response.url();
      if (url.includes('404-caveman.gif')) {
        cavemanAssetStatuses.push(response.status());
      }
    });

    const response = await page.goto('/this-route-does-not-exist-v1042');
    expect(response?.status()).toBe(404);

    // Works unauthenticated without redirecting to /login
    expect(await page.context().cookies()).toHaveLength(0);
    await expect(page).not.toHaveURL(/\/login/);
    await expect(page).toHaveURL(/\/this-route-does-not-exist-v1042$/);

    await expect(page.getByRole('heading', { level: 1, name: MISSING_CODE })).toBeVisible();
    await expect(page.getByRole('heading', { level: 2, name: MISSING_HEADING })).toBeVisible();
    await expect(page.getByText(MISSING_SUBTEXT)).toBeVisible();

    const pageBg = await page
      .locator('.bg-white')
      .first()
      .evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(pageBg).toBe('rgb(255, 255, 255)');

    const illustrationBg = await page
      .getByTestId('not-found-illustration')
      .evaluate((el) => getComputedStyle(el).backgroundImage);
    expect(illustrationBg).toContain('404-caveman.gif');

    const ctaLink = page.getByRole('link', { name: HOME_CTA });
    await expect(ctaLink).toBeVisible();
    const ctaBg = await ctaLink.evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(ctaBg).toBe('rgb(57, 172, 49)');

    expect(externalCdnRequests).toEqual([]);
    expect(cavemanAssetStatuses.length).toBeGreaterThanOrEqual(1);
    expect(cavemanAssetStatuses.every((status) => status === 200)).toBe(true);

    await ctaLink.click();
    await expect(page).toHaveURL(/\/$/);
  });

  test('renders custom 404 on unknown nested routes and returns cleanly to home via client Link', async ({
    page,
  }) => {
    await page.goto('/');
    await expect(page).toHaveURL(/\/$/);

    for (const unknownPath of [
      '/missing-from-home-v1042',
      '/chat/unknown-subpath-v1042',
      '/login/unknown-subpath-v1042',
    ]) {
      const response = await page.goto(unknownPath);
      expect(response?.status()).toBe(404);
      await expect(page).not.toHaveURL(/\/login$/);
      await expect(page.getByRole('heading', { level: 2, name: MISSING_HEADING })).toBeVisible();
    }

    await page.getByRole('link', { name: HOME_CTA }).click();
    await expect(page).toHaveURL(/\/$/);
  });

  test('is responsive across 320, 375, 768, and 1440 viewports with zero horizontal overflow', async ({
    page,
  }) => {
    const viewports = [
      { name: 'wcag-reflow-320', width: 320, height: 568 },
      { name: 'mobile-375', width: 375, height: 812 },
      { name: 'tablet-768', width: 768, height: 1024 },
      { name: 'desktop-1440', width: 1440, height: 900 },
    ];

    for (const vp of viewports) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const response = await page.goto(`/responsive-missing-${vp.name}`);
      expect(response?.status()).toBe(404);

      const overflow = await page.evaluate(() => ({
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
      }));
      expect(
        overflow.scrollWidth,
        `Horizontal overflow at ${vp.name} (${vp.width}x${vp.height})`,
      ).toBeLessThanOrEqual(overflow.innerWidth);

      await expect(page.getByRole('heading', { level: 1, name: MISSING_CODE })).toBeVisible();
      await expect(page.getByRole('heading', { level: 2, name: MISSING_HEADING })).toBeVisible();

      const homeLink = page.getByRole('link', { name: HOME_CTA });
      await homeLink.scrollIntoViewIfNeeded();
      await expect(homeLink).toBeVisible();
    }
  });

  test('honors prefers-reduced-motion with no CSS animations and immediate full opacity', async ({
    page,
  }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const response = await page.goto('/reduced-motion-missing-v1042');
    expect(response?.status()).toBe(404);

    const rootStyles = await page.locator('main').evaluate((el) => {
      const cs = getComputedStyle(el);
      return {
        animationName: cs.animationName,
        opacity: cs.opacity,
        transform: cs.transform,
      };
    });

    expect(rootStyles).toEqual({
      animationName: 'none',
      opacity: '1',
      transform: 'none',
    });
  });

  test('renders 404 and navigates home cleanly with JavaScript disabled', async ({ browser }) => {
    const context = await browser.newContext({ javaScriptEnabled: false });
    try {
      const page = await context.newPage();
      const response = await page.goto('/no-js-missing-page');
      expect(response?.status()).toBe(404);

      await expect(page.getByRole('heading', { level: 1, name: MISSING_CODE })).toBeVisible();
      await expect(page.getByRole('heading', { level: 2, name: MISSING_HEADING })).toBeVisible();
      await expect(page.getByText(MISSING_SUBTEXT)).toBeVisible();

      await page.getByRole('link', { name: HOME_CTA }).click();
      await expect(page).toHaveURL(/\/$/);
    } finally {
      await context.close();
    }
  });
});
