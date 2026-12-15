import { expect, test } from '@playwright/test';

test.describe('WikiMe Knowledge Loop E2E (Mocked)', () => {
  test('authenticated user uploads, reviews, confirms to library, asks paraphrased & unanswerable questions, and clears caches on logout', async ({
    page,
  }) => {
    test.setTimeout(60_000);
    let hasSession = true;
    let pollCount = 0;
    let indexedMemoryCreated = false;
    let draftTitle = 'PgBouncer Transaction Pooling Notes';
    let draftSummary = 'Use transaction pooling to multiplex service sessions.';

    const sessionPayload = {
      access_token: 'e2e.knowledge.jwt',
      token_type: 'bearer',
      expires_in: 900,
      user: {
        id: 'usr_e2e_1',
        email: 'owner@wikime.dev',
        display_name: 'WikiMe Owner',
      },
      workspace: {
        id: 'ws_e2e_1',
        org_id: 'org_e2e_1',
        name: 'Personal',
        role: 'owner',
      },
    };

    const buildDraft = (status: 'QUEUED' | 'AWAITING_REVIEW' | 'INDEXED', revision: number) => ({
      ingest_id: 'ing_e2e_1',
      item_id: status === 'INDEXED' ? 'mem_e2e_1' : null,
      status,
      review_revision: revision,
      title: draftTitle,
      summary: draftSummary,
      topics: ['PostgreSQL', 'PgBouncer'],
      entities: ['PgBouncer'],
      claims: ['Transaction pooling multiplexes client sessions over fixed server sockets.'],
      sources: [
        {
          source_id: 'src_e2e_1',
          source_kind: 'file',
          original_filename: 'pgbouncer-notes.md',
          byte_size: 128,
          page_count: 1,
          char_count: 96,
          extraction_status: 'EXTRACTED',
          download_url: '/api/v1/memories/mem_e2e_1/sources/src_e2e_1',
        },
      ],
      extracted_text_preview:
        'Transaction pooling multiplexes client sessions over a fixed server socket pool.',
      warnings: [],
      conflicts: [],
      failure: null,
      created_at: '2026-12-10T10:00:00Z',
      updated_at: '2026-12-10T10:00:05Z',
    });

    await page.route('**/api/v1/auth/**', async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith('/refresh') && route.request().method() === 'POST') {
        if (hasSession) {
          await route.fulfill({ json: sessionPayload });
        } else {
          await route.fulfill({ status: 401, json: { detail: 'Signed out' } });
        }
        return;
      }
      if (url.pathname.endsWith('/logout') && route.request().method() === 'POST') {
        hasSession = false;
        await route.fulfill({ json: { status: 'ok' } });
        return;
      }
      if (url.pathname.endsWith('/capabilities')) {
        await route.fulfill({
          json: {
            email_signup: { enabled: true },
            oauth: { google: { enabled: false }, github: { enabled: false } },
          },
        });
        return;
      }
      await route.continue();
    });

    await page.route('**/api/v1/chat/capabilities', async (route) => {
      await route.fulfill({
        json: {
          default_model_profile: 'everyday',
          default_effort: 'low',
          models: [
            { id: 'everyday', label: 'Everyday — Nemotron Lightning', available: true },
            { id: 'reasoning', label: 'Deep reasoning — Nemotron Super', available: true },
          ],
        },
      });
    });

    await page.route('**/api/v1/conversations**', async (route) => {
      await route.fulfill({ json: { items: [] } });
    });

    await page.route('**/api/v1/conflicts**', async (route) => {
      await route.fulfill({ json: { conflicts: [] } });
    });

    await page.route('**/api/v1/dead-reports**', async (route) => {
      await route.fulfill({ json: { items: [] } });
    });

    await page.route('**/api/v1/ingest**', async (route) => {
      const request = route.request();
      const url = new URL(request.url());

      if (url.pathname === '/api/v1/ingest' && request.method() === 'GET') {
        await route.fulfill({ json: { items: [] } });
        return;
      }

      if (url.pathname === '/api/v1/ingest' && request.method() === 'POST') {
        pollCount = 0;
        await route.fulfill({
          status: 202,
          json: {
            ingest_id: 'ing_e2e_1',
            job_id: 'job_e2e_1',
            status: 'QUEUED',
            review_revision: 1,
            message: 'Upload received—processing.',
          },
        });
        return;
      }

      if (url.pathname === '/api/v1/ingest/ing_e2e_1' && request.method() === 'GET') {
        pollCount += 1;
        const draft = pollCount >= 1 ? buildDraft('AWAITING_REVIEW', 2) : buildDraft('QUEUED', 1);
        await route.fulfill({ json: draft });
        return;
      }

      if (url.pathname === '/api/v1/ingest/ing_e2e_1/confirm' && request.method() === 'POST') {
        const body = request.postDataJSON() as { title?: string; summary?: string } | null;
        if (body?.title) draftTitle = body.title;
        if (body?.summary) draftSummary = body.summary;
        indexedMemoryCreated = true;
        await route.fulfill({ json: buildDraft('INDEXED', 3) });
        return;
      }

      await route.continue();
    });

    await page.route('**/api/v1/memories**', async (route) => {
      const items = indexedMemoryCreated
        ? [
            {
              item_id: 'mem_e2e_1',
              title: draftTitle,
              summary: draftSummary,
              source_kind: 'file',
              lifecycle_status: 'INDEXED',
              topics: ['PostgreSQL', 'PgBouncer'],
              entities: ['PgBouncer'],
              version_number: 1,
              chunks_count: 2,
              created_at: '2026-12-10T10:00:00Z',
              updated_at: '2026-12-10T10:00:10Z',
            },
          ]
        : [];
      await route.fulfill({ json: { items, total: items.length } });
    });

    await page.route('**/api/v1/chat', async (route) => {
      const body = route.request().postDataJSON() as { query?: string } | null;
      const query = (body?.query ?? '').toLowerCase();

      if (query.includes('mars') || query.includes('unanswerable')) {
        const sse = [
          'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
          'event: no_answer\ndata: {"message":"Nothing found in your saved knowledge."}\n\n',
          'event: done\ndata: {"conversation_id":"conv_e2e_1","status":"no_answer"}\n\n',
        ].join('');
        await route.fulfill({
          status: 200,
          headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
          body: sse,
        });
        return;
      }

      const sse = [
        'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
        'event: status\ndata: {"stage":"generating","message":"Preparing your answer..."}\n\n',
        'event: token\ndata: {"token":"Transaction pooling multiplexes client sessions "}\n\n',
        'event: token\ndata: {"token":"over a fixed server socket pool."}\n\n',
        'event: citation\ndata: {"item_id":"mem_e2e_1","chunk_id":"chk_1","title":"PgBouncer Architecture Revised","filename":"pgbouncer-notes.md","page_number":1,"snippet":"Transaction pooling multiplexes client sessions over a fixed server socket pool.","similarity":0.91,"rerank_score":0.91,"source_download_url":"/api/v1/memories/mem_e2e_1/sources/src_e2e_1"}\n\n',
        'event: done\ndata: {"conversation_id":"conv_e2e_1","message_id":"msg_1","status":"completed"}\n\n',
      ].join('');

      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
        body: sse,
      });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    // Wait for initial chat composer hydration before triggering global shortcut
    const promptInput = page.getByLabel('Prompt');
    await expect(promptInput).toBeVisible();

    // 1. Trigger Quick Capture Bar via Control+Shift+K, upload note, review, and save to memory
    await page.keyboard.press('Control+Shift+K');
    const quickCaptureInput = page.getByLabel('Paste link or note');
    await expect(quickCaptureInput).toBeVisible();
    await quickCaptureInput.fill(
      'Transaction pooling multiplexes client sessions over fixed server sockets.',
    );
    await page.getByRole('button', { name: 'Upload', exact: true }).click();

    // Wait for polling transition QUEUED -> AWAITING_REVIEW
    const titleInput = page.getByLabel('Title', { exact: true });
    await expect(titleInput).toBeVisible({ timeout: 10000 });
    await titleInput.fill('PgBouncer Architecture Revised');
    await page.getByRole('button', { name: 'Save to memory' }).click();

    await expect(
      page
        .getByRole('region', { name: /Upload review/i })
        .getByText('Done — saved to memory and available for questions'),
    ).toBeVisible();
    await page.getByRole('button', { name: 'Dismiss completed upload' }).click();

    // 2. Verify newly indexed memory appears in Knowledge Library drawer and closes with Escape
    await page.getByRole('button', { name: 'Library' }).click();
    const libraryDialog = page.getByRole('dialog', { name: 'Knowledge Library' });
    await expect(libraryDialog).toBeVisible();
    await expect(libraryDialog.getByText('PgBouncer Architecture Revised')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(libraryDialog).toHaveCount(0);

    // 3. Interact with PromptInput: expand, cycle effort, select model, and submit query
    await promptInput.click();
    await expect(
      page.locator('[data-state="expanded"]').filter({ has: promptInput }),
    ).toBeVisible();

    await page.getByRole('button', { name: /Cycle effort level/i }).click();
    await expect(page.getByRole('button', { name: 'Cycle effort level (Medium)' })).toBeVisible();

    await page.getByRole('button', { name: /Select model/i }).click();
    await expect(page.getByRole('listbox', { name: 'Select model' })).toBeVisible();
    await page.getByRole('option', { name: 'Deep reasoning — Nemotron Super' }).click();
    await expect(
      page.getByRole('button', { name: 'Select model (Deep reasoning — Nemotron Super)' }),
    ).toBeVisible();

    await promptInput.fill('How does PgBouncer share server sockets?');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    const chatLog = page.getByRole('log');
    await expect(
      chatLog
        .getByText(
          'Transaction pooling multiplexes client sessions over a fixed server socket pool.',
        )
        .first(),
    ).toBeVisible();
    await expect(chatLog.locator('[data-slot="thought-chain"]')).toHaveCount(0);
    await expect(chatLog.locator('.wm-spin-750')).toHaveCount(0);
    const citationButton = chatLog.getByRole('button', {
      name: /PgBouncer Architecture Revised/i,
    });
    await expect(citationButton).toBeVisible();
    await expect(citationButton).toContainText('pgbouncer-notes.md');
    await expect(citationButton).toContainText('p. 1');
    await expect(citationButton).toContainText('0.91');
    await citationButton.click();

    await expect(
      chatLog.getByRole('button', { name: /Download pgbouncer-notes\.md/i }),
    ).toBeVisible();
    await expect(chatLog.getByText('pgbouncer-notes.md · p. 1 · mem_e2e_1')).toBeVisible();

    // 4. Ask unanswerable question -> honest fallback without error alert
    await promptInput.fill('What is the unanswerable Mars password?');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    await expect(chatLog.getByText('Nothing found in your saved knowledge.')).toBeVisible();
    await expect(chatLog.locator('[data-slot="thought-chain"]')).toHaveCount(0);
    await expect(chatLog.locator('.wm-spin-750')).toHaveCount(0);

    // 5. Verify inline GlyphMoundVoiceInput renders smoothly and cancels cleanly
    await page.getByRole('button', { name: 'Use voice input' }).click();
    const cancelVoiceBtn = page.getByRole('button', { name: 'Cancel voice input' });
    await expect(cancelVoiceBtn).toBeVisible();
    await expect(page.locator('[data-variant="glyph"] canvas')).toBeVisible();
    await cancelVoiceBtn.click();
    await expect(cancelVoiceBtn).toHaveCount(0);
    await expect(promptInput).toBeVisible();

    // 6. Logout clears caches and redirects to /login
    const profileMenuBtn = page.getByRole('button', { name: 'User profile menu' });
    await profileMenuBtn.focus();
    await page.keyboard.press('Enter');
    await page.getByRole('menuitem', { name: /signout/i }).click();
    await page.waitForURL('**/login');
  });

  test('staged SSE stream transitions ThoughtChain steps and clears all spinners on completion', async ({
    page,
  }) => {
    await page.route('**/api/v1/auth/**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      const body = path.endsWith('/capabilities')
        ? {
            email_signup: { enabled: true },
            oauth: { google: { enabled: false }, github: { enabled: false } },
          }
        : {
            access_token: 'e2e.staged.jwt',
            token_type: 'bearer',
            expires_in: 900,
            user: {
              id: 'usr_e2e_staged',
              email: 'staged@wikime.dev',
              display_name: 'Staged Tester',
            },
            workspace: {
              id: 'ws_e2e_staged',
              org_id: 'org_e2e_staged',
              name: 'Personal',
              role: 'owner',
            },
          };
      await route.fulfill({ json: body });
    });
    await page.route('**/api/v1/chat/capabilities', async (route) => {
      await route.fulfill({
        json: {
          default_model_profile: 'everyday',
          default_effort: 'low',
          models: [
            { id: 'everyday', label: 'Everyday — Nemotron Lightning', available: true },
            { id: 'reasoning', label: 'Deep reasoning — Nemotron Super', available: true },
          ],
        },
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

    // Stream SSE chunks incrementally through ReadableStream with async delays before token arrival
    await page.addInitScript(() => {
      const originalFetch = window.fetch.bind(window);
      const waiters: Array<() => void> = [];

      Object.assign(window, {
        __advanceStagedSse: () => {
          const next = waiters.shift();
          if (next) next();
        },
      });

      const waitForNextStage = () =>
        new Promise<void>((resolve) => {
          waiters.push(() => {
            window.setTimeout(resolve, 60);
          });
        });

      window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        const method = (
          init?.method ?? (input instanceof Request ? input.method : 'GET')
        ).toUpperCase();

        if (url.includes('/api/v1/chat') && method === 'POST') {
          const encoder = new TextEncoder();
          const stream = new ReadableStream<Uint8Array>({
            async start(controller) {
              await waitForNextStage();
              controller.enqueue(
                encoder.encode(
                  'event: intent\ndata: {"intent":"memory_question","response_mode":"grounded","show_progress":true}\n\n',
                ),
              );
              controller.enqueue(
                encoder.encode(
                  'event: status\ndata: {"stage":"understanding","message":"Understanding your question..."}\n\n',
                ),
              );

              await waitForNextStage();
              controller.enqueue(
                encoder.encode(
                  'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
                ),
              );

              await waitForNextStage();
              controller.enqueue(
                encoder.encode(
                  'event: status\ndata: {"stage":"generating","message":"Preparing your answer..."}\n\n',
                ),
              );

              await waitForNextStage();
              controller.enqueue(
                encoder.encode(
                  'event: token\ndata: {"token":"PgBouncer shares server sockets across client transactions."}\n\n',
                ),
              );
              controller.enqueue(
                encoder.encode(
                  'event: citation\ndata: {"item_id":"mem_staged_1","chunk_id":"chk_staged_1","title":"PgBouncer Pooling","filename":"pgbouncer.md","page_number":2,"snippet":"Shares server sockets across client transactions.","similarity":0.94,"rerank_score":0.94,"source_download_url":"/api/v1/memories/mem_staged_1/sources/src_staged_1"}\n\n',
                ),
              );
              controller.enqueue(
                encoder.encode(
                  'event: done\ndata: {"conversation_id":"conv_staged_1","message_id":"msg_staged_1","status":"completed"}\n\n',
                ),
              );
              controller.close();
            },
          });

          return new Response(stream, {
            status: 200,
            headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
          });
        }

        return originalFetch(input, init);
      };
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    const promptInput = page.getByLabel('Prompt');
    await expect(promptInput).toBeVisible();
    await promptInput.fill('How does PgBouncer multiplex connections?');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    const chatLog = page.getByRole('log');
    const stepUnderstanding = chatLog
      .locator('[data-slot="thought-chain-step"]')
      .filter({ hasText: 'Understanding your question' });
    const stepRetrieving = chatLog
      .locator('[data-slot="thought-chain-step"]')
      .filter({ hasText: 'Checking your saved knowledge' });
    const stepGenerating = chatLog
      .locator('[data-slot="thought-chain-step"]')
      .filter({ hasText: 'Preparing your answer' });

    // Initial neutral pending indicator before intent/status arrives
    await expect(chatLog.getByTestId('chat-pending-intent')).toBeVisible();
    await expect(chatLog.locator('[data-slot="thought-chain"]')).toHaveCount(0);

    // Stage 1: Understanding your question (active)
    await page.evaluate(() => {
      (window as unknown as { __advanceStagedSse: () => void }).__advanceStagedSse();
    });
    await expect(stepUnderstanding).toHaveAttribute('data-status', 'active');
    await expect(stepRetrieving).toHaveAttribute('data-status', 'pending');
    await expect(stepGenerating).toHaveAttribute('data-status', 'pending');
    await expect(chatLog.locator('.wm-spin-750')).toHaveCount(1);

    // Stage 2: Checking your saved knowledge (retrieving)
    await page.evaluate(() => {
      (window as unknown as { __advanceStagedSse: () => void }).__advanceStagedSse();
    });
    await expect(stepUnderstanding).toHaveAttribute('data-status', 'done');
    await expect(stepRetrieving).toHaveAttribute('data-status', 'active');
    await expect(stepGenerating).toHaveAttribute('data-status', 'pending');
    await expect(chatLog.locator('.wm-spin-750')).toHaveCount(1);

    // Stage 3: Preparing your answer (generating)
    await page.evaluate(() => {
      (window as unknown as { __advanceStagedSse: () => void }).__advanceStagedSse();
    });
    await expect(stepUnderstanding).toHaveAttribute('data-status', 'done');
    await expect(stepRetrieving).toHaveAttribute('data-status', 'done');
    await expect(stepGenerating).toHaveAttribute('data-status', 'active');
    await expect(chatLog.locator('.wm-spin-750')).toHaveCount(1);

    // Final stage: token + citation + done
    await page.evaluate(() => {
      (window as unknown as { __advanceStagedSse: () => void }).__advanceStagedSse();
    });
    await expect(
      chatLog.getByText('PgBouncer shares server sockets across client transactions.').first(),
    ).toBeVisible();
    await expect(chatLog.getByRole('button', { name: /PgBouncer Pooling/i })).toBeVisible();

    // Verify ThoughtChain exits and zero spinners remain after completion
    await expect(chatLog.locator('[data-slot="thought-chain"]')).toHaveCount(0);
    await expect(chatLog.locator('.wm-spin-750')).toHaveCount(0);
  });

  test('supports /upload entry without empty chat creation, greeting without ThoughtChain flash, and /chat/[chatId] reload hydration', async ({
    page,
  }) => {
    const validChatId = '11111111111111111111111111111111';
    const convUuid = '11111111-1111-1111-1111-111111111111';

    await page.route('**/api/v1/auth/**', async (route) => {
      const url = new URL(route.request().url());
      if (url.pathname.endsWith('/refresh') && route.request().method() === 'POST') {
        await route.fulfill({
          json: {
            access_token: 'e2e.v1049.jwt',
            token_type: 'bearer',
            expires_in: 900,
            user: {
              id: 'usr_v1049',
              email: 'owner@wikime.dev',
              display_name: 'Owner',
              preferred_model_profile: 'everyday',
              preferred_effort_everyday: 'low',
              preferred_effort_reasoning: 'high',
            },
            workspace: { id: 'ws_1', org_id: 'org_1', name: 'Personal', role: 'owner' },
          },
        });
        return;
      }
      await route.fulfill({
        json: {
          email_signup: { enabled: true },
          oauth: { google: { enabled: false }, github: { enabled: false } },
        },
      });
    });

    await page.route('**/api/v1/chat/capabilities', async (route) => {
      await route.fulfill({
        json: {
          default_model_profile: 'everyday',
          default_effort: 'low',
          models: [
            { id: 'everyday', label: 'Everyday — Nemotron Lightning', available: true },
            { id: 'reasoning', label: 'Deep reasoning — Nemotron Super', available: true },
          ],
        },
      });
    });

    await page.route('**/api/v1/conversations**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith(`/${validChatId}`) || path.endsWith(`/${convUuid}`)) {
        await route.fulfill({
          json: {
            id: convUuid,
            chat_id: validChatId,
            title: 'Greeting thread',
            timestamp: '2026-12-15T10:00:00Z',
            messages: [
              { id: 'm1', role: 'user', content: 'hi', timestamp: '2026-12-15T10:00:00Z' },
              {
                id: 'm2',
                role: 'assistant',
                content: 'Hi there! How can I help?',
                timestamp: '2026-12-15T10:00:01Z',
              },
            ],
            ingests: [],
          },
        });
        return;
      }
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
        `event: conversation\ndata: {"conversation_id":"${convUuid}","chat_id":"${validChatId}"}\n\n`,
        'event: intent\ndata: {"intent":"greeting","response_mode":"conversational","show_progress":false}\n\n',
        'event: token\ndata: {"token":"Hi there! How can I help?"}\n\n',
        `event: done\ndata: {"conversation_id":"${convUuid}","status":"completed"}\n\n`,
      ].join('');
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
        body: sse,
      });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    // Bare /upload enters upload workspace cleanly without creating a chat
    const promptInput = page.getByLabel('Prompt');
    await promptInput.fill('/upload');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(page.getByText('Drop files or type notes to save to your memory')).toBeVisible();
    await expect(page).toHaveURL(/\/chat$/);
    await page.getByRole('button', { name: 'Cancel' }).click();

    // Greeting routes to /chat/[chatId] with zero ThoughtChain flash and reloads cleanly
    await promptInput.fill('hi');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(page.getByText('Hi there! How can I help?')).toBeVisible();
    await expect(page.locator('[data-slot="thought-chain"]')).toHaveCount(0);
    await expect(page).toHaveURL(new RegExp(`/chat/${validChatId}$`));

    await page.reload();
    await expect(page.getByText('Hi there! How can I help?')).toBeVisible();
  });
});
