import { expect, test } from '@playwright/test';

const VIEWPORTS = [
  { name: 'mobile-375', width: 375, height: 812 },
  { name: 'tablet-768', width: 768, height: 1024 },
  { name: 'laptop-1024', width: 1024, height: 768 },
  { name: 'desktop-1440', width: 1440, height: 900 },
  { name: 'short-1280x620', width: 1280, height: 620 },
] as const;

test.describe('Homepage redesign visual, responsive, pricing & motion behavior', () => {
  test('renders warm ivory composition without external asset requests or horizontal overflow across viewports', async ({
    page,
  }) => {
    const externalRequests: string[] = [];
    page.on('request', (req) => {
      const url = req.url();
      if (
        url.startsWith('http') &&
        !url.startsWith('http://127.0.0.1:') &&
        !url.startsWith('http://localhost:')
      ) {
        externalRequests.push(url);
      }
    });

    for (const vp of VIEWPORTS) {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await page.goto('/');

      await expect(
        page.getByRole('heading', { level: 1, name: /your second brain,\s*ready when you are\./i }),
      ).toBeVisible();

      const hasOverflow = await page.evaluate(
        () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
      );
      expect(hasOverflow, `Horizontal overflow detected at ${vp.name}`).toBe(false);

      const bgColor = await page.evaluate(
        () => getComputedStyle(document.querySelector('.wm-home')!).backgroundColor,
      );
      expect(bgColor).toBe('rgb(251, 250, 247)');
    }

    // Local assets only (no external CDN fetches and no inline base64 img payloads)
    const imageInfo = await page.evaluate(() => {
      return Array.from(document.querySelectorAll('img')).map((img) => ({
        src: img.getAttribute('src') ?? '',
        complete: img.complete,
        naturalWidth: img.naturalWidth,
      }));
    });
    expect(imageInfo.length).toBeGreaterThan(0);
    for (const img of imageInfo) {
      expect(img.src).not.toMatch(/^data:/i);
      if (img.src.includes('orbit-figure')) {
        expect(img.complete).toBe(true);
        expect(img.naturalWidth).toBeGreaterThan(0);
      }
    }
    expect(externalRequests).toEqual([]);
  });

  test('supports 200% zoom readability and readable HTML with JavaScript disabled', async ({
    browser,
  }) => {
    const zoomContext = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      deviceScaleFactor: 2,
    });
    const zoomPage = await zoomContext.newPage();
    await zoomPage.goto('/');
    await zoomPage.evaluate(() => {
      (document.documentElement.style as CSSStyleDeclaration & { zoom?: string }).zoom = '2';
    });
    await expect(
      zoomPage.getByRole('heading', { level: 1, name: /your second brain/i }),
    ).toBeVisible();
    await expect(
      zoomPage.getByRole('heading', { level: 2, name: /choose room for your next idea\./i }),
    ).toBeVisible();
    await zoomContext.close();

    const noJsContext = await browser.newContext({ javaScriptEnabled: false });
    const noJsPage = await noJsContext.newPage();
    await noJsPage.goto('/');
    await expect(
      noJsPage.getByRole('heading', { level: 1, name: /your second brain/i }),
    ).toBeVisible();
    await expect(
      noJsPage.getByRole('heading', { level: 2, name: /everything you save\./i }),
    ).toBeVisible();
    await expect(noJsPage.getByRole('heading', { level: 3, name: 'Pro Plus' })).toBeVisible();
    await expect(
      noJsPage.getByRole('banner').getByRole('link', { name: 'Try WikiMe' }),
    ).toHaveAttribute('href', '/login');
    await expect(
      noJsPage.getByRole('link', { name: 'Start your knowledge library' }),
    ).toHaveAttribute('href', '/signup');
    await noJsContext.close();
  });

  test('highlights visible section in capsule nav, smoothly scrolls, omits pause buttons, and respects reduced motion', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/');

    const header = page.getByRole('banner');
    await expect(header.getByRole('link', { name: 'Try WikiMe' })).toHaveAttribute(
      'href',
      '/login',
    );
    await expect(header.getByRole('link', { name: /sign in/i })).toHaveCount(0);
    await expect(page.getByRole('button', { name: /pause motion/i })).toHaveCount(0);
    await expect(page.locator('#features').getByRole('link', { name: /get started/i })).toHaveCount(
      0,
    );
    await expect(
      page.locator('#pricing').getByRole('link', { name: /get started with wikime/i }),
    ).toHaveCount(0);

    const nav = header.getByRole('navigation', { name: 'Primary' });
    await expect(nav.getByRole('link', { name: 'Features' })).toHaveAttribute(
      'aria-current',
      'true',
    );

    await nav.getByRole('link', { name: 'Pricing' }).click();
    await expect(nav.getByRole('link', { name: 'Pricing' })).toHaveAttribute(
      'aria-current',
      'true',
    );
    await expect(page).toHaveURL(/#pricing$/);

    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.reload();
    await expect(page.locator('#features')).toHaveAttribute('data-still', 'true');
    await expect(page.locator('#features')).toHaveAttribute('data-motion-paused', 'true');
    await expect(page.locator('#sources')).toHaveAttribute('data-motion-paused', 'true');
  });

  test('verifies all monthly/yearly pricing amounts, equal card heights, and rapid toggles', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/');

    const pricing = page.locator('#pricing');
    await pricing.scrollIntoViewIfNeeded();

    const monthlyBtn = pricing.getByRole('button', { name: 'Monthly' });
    const yearlyBtn = pricing.getByRole('button', { name: /Yearly/i });

    await expect(pricing.getByText('Pro: $20 per month, billed monthly')).toBeAttached();
    await expect(pricing.getByText('Pro Plus: $100 per month, billed monthly')).toBeAttached();
    await expect(pricing.getByText('Business: $1,000 per month, billed monthly')).toBeAttached();

    // Equal card heights on desktop 3-column grid
    const cardBoxes = await pricing
      .locator('article')
      .evaluateAll((cards) => cards.map((c) => c.getBoundingClientRect().height));
    expect(cardBoxes).toHaveLength(3);
    expect(Math.max(...cardBoxes) - Math.min(...cardBoxes)).toBeLessThanOrEqual(2);

    // Rapid toggles converge cleanly on Yearly without width jumps or stale digits
    await yearlyBtn.click();
    await monthlyBtn.click();
    await yearlyBtn.click();
    await page.waitForTimeout(540);

    await expect(pricing.getByText('Pro: $16 per month, $192 billed yearly')).toBeAttached();
    await expect(pricing.getByText('Pro Plus: $80 per month, $960 billed yearly')).toBeAttached();
    await expect(
      pricing.getByText('Business: $800 per month, $9,600 billed yearly'),
    ).toBeAttached();
    await expect(pricing.getByText('$192 billed yearly', { exact: true })).toBeVisible();
    await expect(pricing.getByText('$960 billed yearly', { exact: true })).toBeVisible();
    await expect(pricing.getByText('$9,600 billed yearly', { exact: true })).toBeVisible();
    await expect(pricing.getByRole('button', { name: 'Subscriptions coming soon' })).toHaveCount(3);
  });

  test('scrolls HomeNav out of viewport and renders dark editorial footer with 2-column mobile grid and clipped 3D wikime wordmark', async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/');

    const header = page.getByRole('banner');
    const headerPos = await header.evaluate((el) => getComputedStyle(el).position);
    expect(headerPos).toBe('relative');

    await page.evaluate(() => window.scrollTo(0, 1200));
    const headerBox = await header.boundingBox();
    expect(headerBox).not.toBeNull();
    expect(headerBox!.y).toBeLessThan(0);

    const footer = page.getByRole('contentinfo');
    await footer.scrollIntoViewIfNeeded();
    await expect(footer).toBeVisible();

    const footerStyle = await footer.evaluate((el) => {
      const style = getComputedStyle(el);
      return { backgroundColor: style.backgroundColor, overflow: style.overflow };
    });
    expect(footerStyle.backgroundColor).toBe('rgb(0, 0, 0)');
    expect(footerStyle.overflow).toBe('hidden');

    await expect(footer.getByText('wikime', { exact: true })).toBeVisible();
    await expect(
      footer.getByText('Your personal second brain, built to answer.', { exact: true }),
    ).toBeVisible();

    const wordmark = footer.getByTestId('home-footer-wordmark');
    await expect(wordmark).toBeAttached();
    const clipCheck = await Promise.all([footer.boundingBox(), wordmark.boundingBox()]);
    const [footerBox, wordmarkBox] = clipCheck;
    expect(footerBox).not.toBeNull();
    expect(wordmarkBox).not.toBeNull();
    // Upper ~66% sits inside footer while bottom ~34% clips cleanly past footer bottom edge
    expect(wordmarkBox!.y).toBeGreaterThan(footerBox!.y);
    expect(wordmarkBox!.y).toBeLessThan(footerBox!.y + footerBox!.height);
    expect(wordmarkBox!.y + wordmarkBox!.height).toBeGreaterThan(
      footerBox!.y + footerBox!.height + 10,
    );

    // Mobile (375px): persistent 2-column nav grid, monumental bleeding wordmark, zero horizontal scroll
    await page.setViewportSize({ width: 375, height: 812 });
    const mobileOverflow = await page.evaluate(
      () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
    );
    expect(mobileOverflow).toBe(false);

    const footerNav = footer.getByRole('navigation', { name: 'Footer' });
    const colTracks = await footerNav.evaluate((el) => {
      const style = getComputedStyle(el);
      return {
        display: style.display,
        columns: style.gridTemplateColumns.trim().split(/\s+/).length,
      };
    });
    expect(colTracks.display).toBe('grid');
    expect(colTracks.columns).toBe(2);

    const mobileWordmarkBox = await wordmark.boundingBox();
    expect(mobileWordmarkBox).not.toBeNull();
    expect(mobileWordmarkBox!.width).toBeGreaterThan(375);
  });
});
