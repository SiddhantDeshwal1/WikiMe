import { test, expect } from '@playwright/test';

for (const reducedMotion of ['no-preference', 'reduce'] as const) {
  test(`overlays retain exit presence, restore focus and reopen (${reducedMotion})`, async ({
    page,
  }, testInfo) => {
    await page.emulateMedia({ reducedMotion });
    await page.route('**/api/v1/auth/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      const body = path.endsWith('capabilities')
        ? {
            email_signup: { enabled: true },
            oauth: { google: { enabled: false }, github: { enabled: false } },
          }
        : {
            access_token: 'motion-test',
            token_type: 'bearer',
            expires_in: 900,
            user: { id: 'motion-user', email: 'motion@example.test', display_name: 'Motion Test' },
            workspace: {
              id: 'motion-workspace',
              org_id: 'motion-org',
              name: 'Personal',
              role: 'owner',
            },
          };
      await route.fulfill({ json: body });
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
    await page.goto('/chat');
    const search = page.getByRole('button', { name: 'Search', exact: true }).first();
    await page.evaluate(() => {
      const samples: number[] = [];
      const longTasks: number[] = [];
      let last = performance.now();
      let frame = 0;
      const observe = new PerformanceObserver((entries) =>
        entries.getEntries().forEach((entry) => longTasks.push(entry.duration)),
      );
      observe.observe({ type: 'longtask', buffered: false });
      const tick = (now: number) => {
        samples.push(now - last);
        last = now;
        frame = requestAnimationFrame(tick);
      };
      frame = requestAnimationFrame(tick);
      Object.assign(window, {
        finishMotionTrace: () => {
          cancelAnimationFrame(frame);
          observe.disconnect();
          return { frameIntervalsMs: samples.slice(1), longTasksMs: longTasks };
        },
      });
    });
    await search.click();
    const dialog = page.getByRole('dialog', { name: 'Universal Search' });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('textbox')).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(search).toBeFocused();
    for (let i = 0; i < 3; i++) {
      await search.click();
      await expect(dialog).toBeVisible();
      await page.keyboard.press('Escape');
      await expect(dialog).toHaveCount(0);
    }
    const metrics = await page.evaluate(() =>
      (window as unknown as { finishMotionTrace: () => unknown }).finishMotionTrace(),
    );
    await testInfo.attach('motion-timing.json', {
      body: JSON.stringify(metrics),
      contentType: 'application/json',
    });
    await search.click();
    await dialog.evaluate(async (element) => {
      await Promise.all(
        element.getAnimations().map((animation) => animation.finished.catch(() => {})),
      );
    });
    await page.screenshot({ path: `test-results/motion-${reducedMotion}-open.png` });
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await page.setViewportSize({ width: 390, height: 844 });
    const menu = page.getByRole('button', { name: 'Open navigation menu' });
    await menu.click();
    const nav = page.getByRole('dialog', { name: 'Mobile navigation drawer' });
    await expect(nav).toBeVisible();
    await nav.evaluate(async (element) => {
      await Promise.all(
        element.getAnimations().map((animation) => animation.finished.catch(() => {})),
      );
    });
    await page.screenshot({ path: `test-results/motion-${reducedMotion}-mobile.png` });
    await page.keyboard.press('Escape');
    await expect(nav).toHaveCount(0);
    await expect(menu).toBeFocused();
  });
}
