import { expect, test } from '@playwright/test';

const MISSING_HEADING = 'Boo! Page missing!';
const MISSING_SUBTEXT = /Whoops! This page must be a ghost/;
const DETAILS_SUMMARY = 'What means 404?';
const DETAILS_EXPLANATION = /A 404 means this address does not point to an available page\./;

test.describe('404 Not Found Page', () => {
  test('returns HTTP 404 unauthenticated, loads local ghost asset without external CDN, and navigates home', async ({
    page,
  }) => {
    const externalCdnRequests: string[] = [];
    const ghostAssetStatuses: number[] = [];

    page.on('request', (request) => {
      const url = request.url();
      if (url.includes('cdn.21st.dev')) {
        externalCdnRequests.push(url);
      }
    });

    page.on('response', (response) => {
      const url = response.url();
      if (url.includes('ghost-404.png')) {
        ghostAssetStatuses.push(response.status());
      }
    });

    const response = await page.goto('/this-route-does-not-exist-v1036');
    expect(response?.status()).toBe(404);

    // Works unauthenticated without redirecting to /login
    expect(await page.context().cookies()).toHaveLength(0);
    await expect(page).not.toHaveURL(/\/login/);
    await expect(page).toHaveURL(/\/this-route-does-not-exist-v1036$/);

    await expect(page.getByRole('heading', { name: MISSING_HEADING })).toBeVisible();
    await expect(page.getByText(MISSING_SUBTEXT)).toBeVisible();

    const pageBg = await page
      .locator('div.bg-white')
      .first()
      .evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(pageBg).toBe('rgb(255, 255, 255)');

    const ghostImage = page.locator('img[src*="ghost-404.png"]');
    await expect(ghostImage).toBeVisible();
    const imageLoaded = await ghostImage.evaluate((img) => {
      const el = img as HTMLImageElement;
      return el.complete && el.naturalWidth > 0;
    });
    expect(imageLoaded).toBe(true);

    expect(externalCdnRequests).toEqual([]);
    expect(ghostAssetStatuses.length).toBeGreaterThanOrEqual(1);
    expect(ghostAssetStatuses.every((status) => status === 200)).toBe(true);

    await page.getByRole('link', { name: 'Find shelter' }).click();
    await expect(page).toHaveURL(/\/$/);
  });

  test('toggles "What means 404?" disclosure via mouse and keyboard', async ({ page }) => {
    const response = await page.goto('/disclosure-missing-v1036');
    expect(response?.status()).toBe(404);

    const details = page.locator('details');
    const summary = page.locator('summary', { hasText: DETAILS_SUMMARY });
    const explanation = page.getByText(DETAILS_EXPLANATION);

    await expect(summary).toBeVisible();
    await expect(explanation).not.toBeVisible();
    await expect(details).not.toHaveAttribute('open', '');

    // Mouse expand
    await summary.click();
    await expect(details).toHaveAttribute('open', '');
    await expect(explanation).toBeVisible();

    // Keyboard collapse with Enter
    await summary.focus();
    await page.keyboard.press('Enter');
    await expect(details).not.toHaveAttribute('open', '');
    await expect(explanation).not.toBeVisible();

    // Keyboard expand with Space
    await page.keyboard.press('Space');
    await expect(details).toHaveAttribute('open', '');
    await expect(explanation).toBeVisible();
  });

  test('renders custom 404 on unknown nested routes and returns cleanly to home via client Link', async ({
    page,
  }) => {
    await page.goto('/');
    await expect(page).toHaveURL(/\/$/);

    for (const unknownPath of [
      '/missing-from-home-v1036',
      '/chat/unknown-subpath-v1036',
      '/login/unknown-subpath-v1036',
    ]) {
      const response = await page.goto(unknownPath);
      expect(response?.status()).toBe(404);
      await expect(page).not.toHaveURL(/\/login$/);
      await expect(page.getByRole('heading', { name: MISSING_HEADING })).toBeVisible();
    }

    await page.getByRole('link', { name: 'Find shelter' }).click();
    await expect(page).toHaveURL(/\/$/);
  });

  test('is responsive across mobile, tablet, desktop, short viewport, and 200% zoom with zero horizontal overflow', async ({
    page,
  }) => {
    const viewports = [
      { name: 'mobile', width: 375, height: 812, numeralSize: '80px', headingSize: '30px' },
      { name: 'tablet', width: 768, height: 1024, numeralSize: '120px', headingSize: '48px' },
      { name: 'desktop', width: 1440, height: 900, numeralSize: '120px', headingSize: '48px' },
      {
        name: 'short-desktop',
        width: 1280,
        height: 500,
        numeralSize: '120px',
        headingSize: '48px',
      },
      {
        name: 'zoom-200-desktop',
        width: 640,
        height: 450,
        numeralSize: '80px',
        headingSize: '30px',
      },
      {
        name: 'wcag-reflow-320',
        width: 320,
        height: 568,
        numeralSize: '80px',
        headingSize: '30px',
      },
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

      const leftNumeralSize = await page
        .locator('.wm-404-num-left')
        .evaluate((el) => getComputedStyle(el).fontSize);
      expect(leftNumeralSize).toBe(vp.numeralSize);

      const headingSize = await page
        .getByRole('heading', { name: MISSING_HEADING })
        .evaluate((el) => getComputedStyle(el).fontSize);
      expect(headingSize).toBe(vp.headingSize);

      const findShelterLink = page.getByRole('link', { name: 'Find shelter' });
      await findShelterLink.scrollIntoViewIfNeeded();
      await expect(findShelterLink).toBeVisible();

      const summary = page.locator('summary', { hasText: DETAILS_SUMMARY });
      await summary.scrollIntoViewIfNeeded();
      await expect(summary).toBeVisible();
    }

    // Verify 200% CSS zoom on desktop keeps primary actions reachable without horizontal clipping
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/responsive-missing-css-zoom');
    await page.evaluate(() => {
      document.documentElement.style.zoom = '2';
    });

    const findShelterLink = page.getByRole('link', { name: 'Find shelter' });
    await findShelterLink.scrollIntoViewIfNeeded();
    await expect(findShelterLink).toBeVisible();

    const summary = page.locator('summary', { hasText: DETAILS_SUMMARY });
    await summary.scrollIntoViewIfNeeded();
    await expect(summary).toBeVisible();

    const zoomedContainerWidth = await page
      .locator('.wm-404-container')
      .evaluate((el) => el.getBoundingClientRect().width);
    expect(zoomedContainerWidth).toBeLessThanOrEqual(1440);
  });

  test('honors prefers-reduced-motion with no animations and immediate full opacity', async ({
    page,
  }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' });
    const response = await page.goto('/reduced-motion-missing-v1036');
    expect(response?.status()).toBe(404);

    const styles = await page.evaluate(() => {
      const read = (selector: string) => {
        const el = document.querySelector(selector);
        if (!el) return null;
        const cs = getComputedStyle(el);
        return {
          animationName: cs.animationName,
          opacity: cs.opacity,
          transform: cs.transform,
        };
      };
      return {
        container: read('.wm-404-container'),
        ghostFloat: read('.wm-404-ghost-float'),
        numLeft: read('.wm-404-num-left'),
        numRight: read('.wm-404-num-right'),
        ghostEnter: read('.wm-404-ghost-enter'),
        firstItem: read('.wm-404-item'),
      };
    });

    expect(styles.container).toEqual({
      animationName: 'none',
      opacity: '1',
      transform: 'none',
    });
    expect(styles.ghostFloat?.animationName).toBe('none');
    expect(styles.numLeft).toEqual({
      animationName: 'none',
      opacity: '1',
      transform: 'none',
    });
    expect(styles.numRight).toEqual({
      animationName: 'none',
      opacity: '1',
      transform: 'none',
    });
    expect(styles.ghostEnter).toEqual({
      animationName: 'none',
      opacity: '1',
      transform: 'none',
    });
    expect(styles.firstItem).toEqual({
      animationName: 'none',
      opacity: '1',
      transform: 'none',
    });
  });

  test('renders 404, native <details> disclosure, and home link cleanly with JavaScript disabled', async ({
    browser,
  }) => {
    const context = await browser.newContext({ javaScriptEnabled: false });
    try {
      const page = await context.newPage();
      const response = await page.goto('/no-js-missing-page');
      expect(response?.status()).toBe(404);

      await expect(page.getByRole('heading', { name: MISSING_HEADING })).toBeVisible();
      await expect(page.getByText(MISSING_SUBTEXT)).toBeVisible();

      const summary = page.locator('summary', { hasText: DETAILS_SUMMARY });
      const explanation = page.getByText(DETAILS_EXPLANATION);

      await expect(explanation).not.toBeVisible();
      await summary.click();
      await expect(explanation).toBeVisible();

      await page.getByRole('link', { name: 'Find shelter' }).click();
      await expect(page).toHaveURL(/\/$/);
    } finally {
      await context.close();
    }
  });
});
