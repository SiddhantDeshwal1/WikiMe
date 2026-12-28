import { deflateSync } from 'node:zlib';
import { test, expect, type Page } from '@playwright/test';

const CRC_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let n = 0; n < 256; n += 1) {
    let c = n;
    for (let k = 0; k < 8; k += 1) {
      c = (c & 1) !== 0 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    }
    table[n] = c >>> 0;
  }
  return table;
})();

function crc32(buffer: Buffer): number {
  let crc = 0xffffffff;
  for (let i = 0; i < buffer.length; i += 1) {
    crc = CRC_TABLE[(crc ^ buffer[i]) & 0xff] ^ (crc >>> 8);
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function makePngChunk(type: string, data: Buffer): Buffer {
  const lengthBuf = Buffer.alloc(4);
  lengthBuf.writeUInt32BE(data.length, 0);
  const typeBuf = Buffer.from(type, 'ascii');
  const crcInput = Buffer.concat([typeBuf, data]);
  const crcBuf = Buffer.alloc(4);
  crcBuf.writeUInt32BE(crc32(crcInput), 0);
  return Buffer.concat([lengthBuf, typeBuf, data, crcBuf]);
}

function createSolidPng(
  width: number,
  height: number,
  rgb: readonly [number, number, number],
): Buffer {
  const signature = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr[8] = 8;
  ihdr[9] = 2;
  ihdr[10] = 0;
  ihdr[11] = 0;
  ihdr[12] = 0;

  const rowSize = 1 + width * 3;
  const raw = Buffer.alloc(rowSize * height);
  for (let y = 0; y < height; y += 1) {
    const rowStart = y * rowSize;
    raw[rowStart] = 0;
    for (let x = 0; x < width; x += 1) {
      const px = rowStart + 1 + x * 3;
      raw[px] = rgb[0];
      raw[px + 1] = rgb[1];
      raw[px + 2] = rgb[2];
    }
  }

  return Buffer.concat([
    signature,
    makePngChunk('IHDR', ihdr),
    makePngChunk('IDAT', deflateSync(raw)),
    makePngChunk('IEND', Buffer.alloc(0)),
  ]);
}

async function mockMotionDashboardRoutes(page: Page) {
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
  await page.route('**/api/v1/chat', async (route) => {
    const sse = [
      'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge"}\n\n',
      'event: status\ndata: {"stage":"generating","message":"Preparing your answer"}\n\n',
      'event: token\ndata: {"token":"V1_035 active chat layout verified."}\n\n',
      'event: done\ndata: {"conversation_id":"conv_motion_1","message_id":"msg_motion_1","status":"completed"}\n\n',
    ].join('');
    await route.fulfill({
      status: 200,
      headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
      body: sse,
    });
  });
}

async function assertNoHorizontalOverflow(page: Page) {
  const dims = await page.evaluate(() => ({
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
  }));
  expect(dims.scrollWidth).toBeLessThanOrEqual(dims.innerWidth);
}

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
    const newChatTrigger = page.getByRole('link', { name: 'New chat' }).first();
    await newChatTrigger.focus();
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
    await page.keyboard.press('Control+k');
    const dialog = page.getByRole('dialog', { name: 'Universal Search' });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('textbox')).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(dialog).toHaveCount(0);
    await expect(newChatTrigger).toBeFocused();
    for (let i = 0; i < 3; i++) {
      await page.keyboard.press('Control+k');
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
    await page.keyboard.press('Control+k');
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

for (const reducedMotion of ['no-preference', 'reduce'] as const) {
  test(`V1_035 layout geometry, PlanetaryHorizonBg, composer widths, and responsive overflow (${reducedMotion})`, async ({
    page,
  }) => {
    await page.emulateMedia({ reducedMotion });
    await mockMotionDashboardRoutes(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/chat');

    const horizonBackdrop = page.locator('[data-planetary-static="true"]');
    await expect(horizonBackdrop).toBeVisible();
    await expect(page.locator('[data-planetary-static="true"] feGaussianBlur')).toHaveCount(0);
    const horizonWrapper = page.locator('[data-planetary-paused]');
    await expect(horizonWrapper).toHaveAttribute('data-planetary-paused', 'false');

    // No legacy Chat / Upload / Explore navigation buttons on /chat landing
    await expect(page.getByRole('button', { name: /^(Chat|Upload|Explore)$/i })).toHaveCount(0);

    const promptInput = page.getByLabel('Prompt');
    const compactComposer = page.locator('[data-state="compact"]').filter({ has: promptInput });
    await expect(compactComposer).toBeVisible();
    await expect
      .poll(async () => Math.round((await compactComposer.boundingBox())?.width ?? 0))
      .toBe(640);
    await expect
      .poll(async () => Math.round((await compactComposer.boundingBox())?.height ?? 0))
      .toBeGreaterThanOrEqual(58);

    await promptInput.click();
    const expandedComposer = page.locator('[data-state="expanded"]').filter({ has: promptInput });
    await expect(expandedComposer).toBeVisible();
    // With the 70%-wider 462px sidebar at 1440px viewport (48px canvas padding), max composer width is 930px.
    await expect
      .poll(async () => Math.round((await expandedComposer.boundingBox())?.width ?? 0))
      .toBe(930);

    // Zero horizontal overflow at 1440x900 with sidebar expanded and collapsed
    const sidebar = page.locator('aside[aria-label="Navigation sidebar"]');
    await expect(sidebar).toHaveAttribute('data-state', 'expanded');
    await assertNoHorizontalOverflow(page);

    await page.getByRole('button', { name: 'Collapse sidebar' }).click();
    await expect(sidebar).toHaveAttribute('data-state', 'collapsed');
    await assertNoHorizontalOverflow(page);
    // Re-focus prompt after clicking sidebar button (blur collapses composer) and confirm 960px expanded width
    await promptInput.click();
    await expect(expandedComposer).toBeVisible();
    await expect
      .poll(async () => Math.round((await expandedComposer.boundingBox())?.width ?? 0))
      .toBe(960);

    await expect(page.getByRole('button', { name: 'Expand sidebar' })).toHaveCount(0);
    await sidebar.click({ position: { x: 24, y: 400 } });
    await expect(sidebar).toHaveAttribute('data-state', 'expanded');

    // Submit message to enter active /chat view, pause planetary motion, and verify absence of legacy buttons
    await promptInput.fill('Verify active chat layout');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(page.getByRole('log')).toContainText('V1_035 active chat layout verified.');
    await expect(page.getByRole('button', { name: /^(Chat|Upload|Explore)$/i })).toHaveCount(0);
    await expect(horizonBackdrop).toBeVisible();
    await expect(horizonWrapper).toHaveAttribute('data-planetary-paused', 'true');

    // 768x1024 overflow check with sidebar expanded and collapsed
    await page.setViewportSize({ width: 768, height: 1024 });
    await expect(sidebar).toHaveAttribute('data-state', 'expanded');
    await assertNoHorizontalOverflow(page);

    await page.getByRole('button', { name: 'Collapse sidebar' }).click();
    await expect(sidebar).toHaveAttribute('data-state', 'collapsed');
    await assertNoHorizontalOverflow(page);

    // 375x812 mobile overflow check with drawer closed and opened
    await page.setViewportSize({ width: 375, height: 812 });
    await assertNoHorizontalOverflow(page);
    await page.getByRole('button', { name: 'Open navigation menu' }).click();
    const mobileDrawer = page.getByRole('dialog', { name: 'Mobile navigation drawer' });
    await expect(mobileDrawer).toBeVisible();
    await assertNoHorizontalOverflow(page);
    await page.keyboard.press('Escape');
    await expect(mobileDrawer).toHaveCount(0);
  });

  test(`96px document attachment tiles, format rejection, and tray exit animation (${reducedMotion})`, async ({
    page,
  }) => {
    await page.emulateMedia({ reducedMotion });
    await mockMotionDashboardRoutes(page);
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/chat');

    const fileInput = page.getByLabel('Attach files');

    // Unsupported image input shows an honest error without attaching a tile
    const unsupportedPng = createSolidPng(120, 80, [48, 120, 220]);
    await fileInput.setInputFiles([
      { name: 'unsupported.png', mimeType: 'image/png', buffer: unsupportedPng },
    ]);
    await expect(page.getByRole('main').getByText(/Unsupported file/i)).toBeVisible();
    await expect(page.getByRole('button', { name: 'Remove unsupported.png' })).toHaveCount(0);

    // Supported document/code attachments render 96px-tall tiles inside the animated tray
    await fileInput.setInputFiles([
      {
        name: 'notes.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Architecture\n', 'utf-8'),
      },
      {
        name: 'app.py',
        mimeType: 'text/x-python',
        buffer: Buffer.from('def main():\n    return 1\n', 'utf-8'),
      },
    ]);

    const removeDoc1Btn = page.getByRole('button', { name: 'Remove notes.md' });
    const removeDoc2Btn = page.getByRole('button', { name: 'Remove app.py' });
    await expect(removeDoc1Btn).toBeVisible();
    await expect(removeDoc2Btn).toBeVisible();

    const doc1Tile = removeDoc1Btn.locator('..');
    const doc2Tile = removeDoc2Btn.locator('..');
    await doc1Tile.evaluate(async (el) => {
      await Promise.all(el.getAnimations().map((a) => a.finished.catch(() => {})));
    });
    await doc2Tile.evaluate(async (el) => {
      await Promise.all(el.getAnimations().map((a) => a.finished.catch(() => {})));
    });

    await expect.poll(async () => Math.round((await doc1Tile.boundingBox())?.height ?? 0)).toBe(96);
    await expect.poll(async () => Math.round((await doc2Tile.boundingBox())?.height ?? 0)).toBe(96);

    // Remove file 1, then track tray height as file 2 is removed until empty
    await removeDoc1Btn.click();
    await expect(removeDoc1Btn).toHaveCount(0);
    await expect(removeDoc2Btn).toBeVisible();

    await page.evaluate(() => {
      const btn = document.querySelector('[aria-label="Remove app.py"]');
      // Button -> DocumentAttachmentTile div -> tray panel div -> tray outer height-animated div
      const trayHeightEl = btn?.parentElement?.parentElement?.parentElement;
      const heights: number[] = [];
      let rafId = 0;
      const sample = () => {
        if (trayHeightEl && trayHeightEl.isConnected) {
          heights.push(Math.round(trayHeightEl.getBoundingClientRect().height * 10) / 10);
        }
        rafId = requestAnimationFrame(sample);
      };
      rafId = requestAnimationFrame(sample);
      Object.assign(window, {
        stopTrayExitTrace: () => {
          cancelAnimationFrame(rafId);
          return heights;
        },
      });
    });

    const removeDoc2Dom = page.locator('[aria-label="Remove app.py"]');
    await removeDoc2Btn.click();
    if (reducedMotion === 'no-preference') {
      await expect(removeDoc2Btn).toHaveCount(0);
      await expect(removeDoc2Dom).toHaveCount(1);
    }
    await expect(removeDoc2Dom).toHaveCount(0);

    const trayHeights = await page.evaluate(() =>
      (window as unknown as { stopTrayExitTrace: () => number[] }).stopTrayExitTrace(),
    );

    if (reducedMotion === 'no-preference') {
      const intermediateHeights = trayHeights.filter((h) => h > 0 && h < 120);
      expect(
        intermediateHeights.length,
        `Expected intermediate tray heights in (0, 120), got: ${JSON.stringify(trayHeights)}`,
      ).toBeGreaterThanOrEqual(1);
    }
  });
}
