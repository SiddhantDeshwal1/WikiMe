import { expect, test, type Page } from '@playwright/test';

const SESSION_PAYLOAD = {
  access_token: 'e2e.v1053.chat.jwt',
  token_type: 'bearer',
  expires_in: 900,
  user: {
    id: 'usr_v1053_chat',
    email: 'owner@wikime.dev',
    display_name: 'Lifecycle Tester',
    preferred_model_profile: 'everyday',
    preferred_effort_everyday: 'low',
    preferred_effort_reasoning: 'high',
  },
  workspace: {
    id: 'ws_v1053_chat',
    org_id: 'org_v1053_chat',
    name: 'Personal',
    role: 'owner',
  },
};

const AUTH_EXPIRED_MESSAGE = 'Your session expired. Please sign in again to resend your message.';
const EMPTY_STREAM_ERROR_MESSAGE =
  'The response ended unexpectedly before completing. Please retry.';

async function installBaseRoutes(
  page: Page,
  options?: {
    conversations?: Array<{
      id: string;
      chat_id?: string;
      title: string;
      timestamp: string;
      messages?: Array<{
        id: string;
        role: 'user' | 'assistant';
        content: string;
        timestamp: string;
      }>;
    }>;
    onRefresh?: () => boolean;
  },
) {
  const conversations = options?.conversations ?? [];

  await page.route('**/api/v1/auth/**', async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();

    if (url.pathname.endsWith('/refresh') && method === 'POST') {
      const ok = options?.onRefresh ? options.onRefresh() : true;
      if (ok) {
        await route.fulfill({ json: SESSION_PAYLOAD });
      } else {
        await route.fulfill({ status: 401, json: { detail: 'Refresh expired' } });
      }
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
    if (url.pathname.endsWith('/logout')) {
      await route.fulfill({ json: { status: 'ok' } });
      return;
    }
    await route.fulfill({ json: SESSION_PAYLOAD });
  });

  await page.route('**/api/v1/chat/capabilities', async (route) => {
    await route.fulfill({
      json: {
        default_model_profile: 'everyday',
        default_effort: 'low',
        models: [
          {
            id: 'everyday',
            label: 'Nemotron 3.5 Lightning 30B',
            enabled: true,
            default_effort: 'low',
            supported_efforts: ['low', 'medium', 'high'],
          },
          {
            id: 'reasoning',
            label: 'Nemotron 3.5 Super VL 120B',
            enabled: true,
            default_effort: 'high',
            supported_efforts: ['low', 'medium', 'high'],
          },
        ],
      },
    });
  });

  await page.route('**/api/v1/conversations**', async (route) => {
    const url = new URL(route.request().url());
    const match = conversations.find(
      (c) =>
        url.pathname.endsWith(`/${c.id}`) || (c.chat_id && url.pathname.endsWith(`/${c.chat_id}`)),
    );
    if (match) {
      await route.fulfill({
        json: {
          id: match.id,
          chat_id: match.chat_id,
          title: match.title,
          timestamp: match.timestamp,
          messages: match.messages ?? [],
          ingests: [],
        },
      });
      return;
    }
    await route.fulfill({
      json: {
        items: conversations.map(({ id, chat_id, title, timestamp }) => ({
          id,
          chat_id,
          title,
          timestamp,
        })),
      },
    });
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

  await page.route('**/api/v1/usage/tokens**', async (route) => {
    await route.fulfill({
      json: {
        window_days: 365,
        total_tokens: 1000,
        prompt_tokens: 600,
        completion_tokens: 400,
        windows: [],
      },
    });
  });

  await page.route('**/api/v1/memories**', async (route) => {
    await route.fulfill({ json: { items: [], total: 0 } });
  });
}

test.describe('V1_053 Chat Message Lifecycle E2E (Real Chromium)', () => {
  test('keeps user message visible during delayed SSE and allows immediate post-done pre-EOF Turn 2', async ({
    page,
  }) => {
    await installBaseRoutes(page);

    await page.addInitScript(() => {
      const originalFetch = window.fetch.bind(window);
      const controllers: ReadableStreamDefaultController<Uint8Array>[] = [];
      let chatCalls = 0;

      Object.assign(window, {
        __chatCalls: () => chatCalls,
        __pushSse: (index: number, chunk: string) => {
          controllers[index]?.enqueue(new TextEncoder().encode(chunk));
        },
        __closeSse: (index: number) => {
          controllers[index]?.close();
        },
      });

      window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        const method = (
          init?.method ?? (input instanceof Request ? input.method : 'GET')
        ).toUpperCase();

        if (url.includes('/api/v1/chat') && method === 'POST' && !url.includes('/capabilities')) {
          const idx = chatCalls;
          chatCalls += 1;
          const stream = new ReadableStream<Uint8Array>({
            start(controller) {
              controllers[idx] = controller;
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

    const promptInput = page.getByRole('textbox', { name: 'Prompt' });
    const chatLog = page.getByRole('log');

    await promptInput.fill('Turn 1 delayed question');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    // User message stays visible immediately while Turn 1 SSE has not emitted anything yet
    await expect(chatLog.getByText('Turn 1 delayed question')).toBeVisible();
    await expect(chatLog.getByTestId('chat-pending-intent')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Stop generation' })).toBeVisible();

    // Emit Turn 1 token + done, intentionally leaving the HTTP stream open (pre-EOF)
    await page.evaluate(() => {
      const w = window as unknown as { __pushSse: (idx: number, chunk: string) => void };
      w.__pushSse(
        0,
        'event: conversation\ndata: {"conversation_id":"conv_eof_1","chat_id":"11111111222233334444555566667777"}\n\n',
      );
      w.__pushSse(0, 'event: token\ndata: {"token":"Turn 1 answer"}\n\n');
      w.__pushSse(
        0,
        'event: done\ndata: {"conversation_id":"conv_eof_1","status":"completed"}\n\n',
      );
    });

    await expect(chatLog.getByText('Turn 1 answer')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Stop generation' })).toHaveCount(0);

    // Immediately send Turn 2 BEFORE Turn 1 stream closes
    await expect(promptInput).toBeEnabled();
    await promptInput.fill('Turn 2 pre-EOF question');
    await promptInput.press('Enter');
    await expect(chatLog.getByText('Turn 2 pre-EOF question')).toBeVisible();
    await expect
      .poll(async () =>
        page.evaluate(() => (window as unknown as { __chatCalls: () => number }).__chatCalls()),
      )
      .toBe(2);

    await page.evaluate(() => {
      const w = window as unknown as {
        __pushSse: (idx: number, chunk: string) => void;
        __closeSse: (idx: number) => void;
      };
      w.__pushSse(1, 'event: token\ndata: {"token":"Turn 2 answer"}\n\n');
      w.__pushSse(
        1,
        'event: done\ndata: {"conversation_id":"conv_eof_1","status":"completed"}\n\n',
      );
      w.__closeSse(1);
    });

    await expect(chatLog.getByText('Turn 2 answer')).toBeVisible();

    // Closing Turn 1 late must not corrupt Turn 2 state
    await page.evaluate(() => {
      (window as unknown as { __closeSse: (idx: number) => void }).__closeSse(0);
    });

    const callCount = await page.evaluate(() =>
      (window as unknown as { __chatCalls: () => number }).__chatCalls(),
    );
    expect(callCount).toBe(2);
    await expect(chatLog.getByText('Turn 1 delayed question')).toBeVisible();
    await expect(chatLog.getByText('Turn 1 answer')).toBeVisible();
    await expect(chatLog.getByText('Turn 2 pre-EOF question')).toBeVisible();
    await expect(chatLog.getByText('Turn 2 answer')).toBeVisible();
  });

  test('transitions /chat -> /chat/<chatId> on Turn 1 and persists conversation across reload', async ({
    page,
  }) => {
    const convUuid = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee';
    const chatId = 'aaaaaaaabbbbccccddddeeeeeeeeeeee';

    await installBaseRoutes(page, {
      conversations: [
        {
          id: convUuid,
          chat_id: chatId,
          title: 'Persistence thread',
          timestamp: '2026-12-24T10:00:00Z',
          messages: [
            {
              id: 'm1',
              role: 'user',
              content: 'Does this turn persist?',
              timestamp: '2026-12-24T10:00:00Z',
            },
            {
              id: 'm2',
              role: 'assistant',
              content: 'Yes, it persisted across reload.',
              timestamp: '2026-12-24T10:00:01Z',
            },
          ],
        },
      ],
    });

    await page.route('**/api/v1/chat', async (route) => {
      const sse = [
        `event: conversation\ndata: {"conversation_id":"${convUuid}","chat_id":"${chatId}"}\n\n`,
        'event: token\ndata: {"token":"Yes, it persisted across reload."}\n\n',
        `event: done\ndata: {"conversation_id":"${convUuid}","chat_id":"${chatId}","status":"completed"}\n\n`,
      ].join('');
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
        body: sse,
      });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    await page.getByLabel('Prompt').fill('Does this turn persist?');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    await expect(page).toHaveURL(new RegExp(`/chat/${chatId}$`));
    await expect(page.getByRole('log').getByText('Yes, it persisted across reload.')).toBeVisible();

    await page.reload();
    await expect(page).toHaveURL(new RegExp(`/chat/${chatId}$`));
    await expect(page.getByRole('log').getByText('Does this turn persist?')).toBeVisible();
    await expect(page.getByRole('log').getByText('Yes, it persisted across reload.')).toBeVisible();
  });

  test('aborts old stream with zero bleed when switching conversations mid-stream via Sidebar', async ({
    page,
  }) => {
    const otherConvId = '22222222-2222-2222-2222-222222222222';
    const otherChatId = '22222222222222222222222222222222';

    await installBaseRoutes(page, {
      conversations: [
        {
          id: otherConvId,
          chat_id: otherChatId,
          title: 'Other Existing Chat',
          timestamp: '2026-12-24T09:00:00Z',
          messages: [
            {
              id: 'oc_1',
              role: 'user',
              content: 'Existing question in other chat',
              timestamp: '2026-12-24T09:00:00Z',
            },
            {
              id: 'oc_2',
              role: 'assistant',
              content: 'Existing reply in other chat',
              timestamp: '2026-12-24T09:00:01Z',
            },
          ],
        },
      ],
    });

    await page.addInitScript(() => {
      const originalFetch = window.fetch.bind(window);
      let chatController: ReadableStreamDefaultController<Uint8Array> | null = null;
      let chatAborted = false;

      Object.assign(window, {
        __wasChatAborted: () => chatAborted,
        __pushBleed: (chunk: string) => {
          try {
            chatController?.enqueue(new TextEncoder().encode(chunk));
          } catch {
            // Stream already aborted/closed
          }
        },
      });

      window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        const method = (
          init?.method ?? (input instanceof Request ? input.method : 'GET')
        ).toUpperCase();

        if (url.includes('/api/v1/chat') && method === 'POST' && !url.includes('/capabilities')) {
          init?.signal?.addEventListener('abort', () => {
            chatAborted = true;
          });
          const stream = new ReadableStream<Uint8Array>({
            start(controller) {
              chatController = controller;
              controller.enqueue(
                new TextEncoder().encode(
                  'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
                ),
              );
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

    const expandBtn = page.getByRole('button', { name: 'Expand sidebar' });
    if (await expandBtn.isVisible().catch(() => false)) {
      await expandBtn.click();
    }
    await expect(page.getByText('Other Existing Chat')).toBeVisible();

    await page.getByRole('textbox', { name: 'Prompt' }).fill('Streaming turn that should abort');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(page.getByRole('button', { name: 'Stop generation' })).toBeVisible();

    // Switch conversation mid-stream via Sidebar
    await page.getByText('Other Existing Chat').click();
    await expect(page).toHaveURL(new RegExp(`/chat/${otherChatId}$`));
    await expect(page.getByRole('log').getByText('Existing reply in other chat')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Stop generation' })).toHaveCount(0);

    const aborted = await page.evaluate(() =>
      (window as unknown as { __wasChatAborted: () => boolean }).__wasChatAborted(),
    );
    expect(aborted).toBe(true);

    // Late tokens from old stream must never bleed into the newly selected chat
    await page.evaluate(() => {
      (window as unknown as { __pushBleed: (c: string) => void }).__pushBleed(
        'event: token\ndata: {"token":"LEAKED OLD STREAM TOKEN"}\n\n',
      );
    });
    await page.waitForTimeout(100);
    await expect(page.getByText('LEAKED OLD STREAM TOKEN')).toHaveCount(0);
    await expect(page.getByText('Streaming turn that should abort')).toHaveCount(0);
    await expect(page.getByRole('log').getByText('Existing reply in other chat')).toBeVisible();
  });

  test('preserves pending user turn submitted during slow loadConversation GET', async ({
    page,
  }) => {
    const convUuid = '33333333-3333-3333-3333-333333333333';
    const chatId = '33333333333333333333333333333333';

    await installBaseRoutes(page);

    await page.addInitScript(
      ({ targetChatId, targetConvUuid }) => {
        const originalFetch = window.fetch.bind(window);
        let resolveSlowGet: (() => void) | null = null;
        let slowGetStarted = false;

        Object.assign(window, {
          __isSlowGetStarted: () => slowGetStarted,
          __resolveSlowGet: () => {
            resolveSlowGet?.();
          },
        });

        window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url =
            typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
          const method = (
            init?.method ?? (input instanceof Request ? input.method : 'GET')
          ).toUpperCase();

          if (url.includes(`/api/v1/conversations/${targetChatId}`) && method === 'GET') {
            slowGetStarted = true;
            await new Promise<void>((resolve) => {
              resolveSlowGet = resolve;
            });
            return new Response(
              JSON.stringify({
                id: targetConvUuid,
                chat_id: targetChatId,
                title: 'Slow hydration chat',
                timestamp: '2026-12-24T08:00:00Z',
                messages: [
                  {
                    id: 'srv_1',
                    role: 'user',
                    content: 'Earlier server question',
                    timestamp: '2026-12-24T08:00:00Z',
                  },
                  {
                    id: 'srv_2',
                    role: 'assistant',
                    content: 'Earlier server answer',
                    timestamp: '2026-12-24T08:00:01Z',
                  },
                ],
                ingests: [],
              }),
              { status: 200, headers: { 'Content-Type': 'application/json' } },
            );
          }

          if (url.includes('/api/v1/chat') && method === 'POST' && !url.includes('/capabilities')) {
            const stream = new ReadableStream<Uint8Array>({
              start(controller) {
                controller.enqueue(
                  new TextEncoder().encode(
                    `event: conversation\ndata: {"conversation_id":"${targetConvUuid}","chat_id":"${targetChatId}"}\n\n`,
                  ),
                );
                controller.enqueue(
                  new TextEncoder().encode(
                    'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
                  ),
                );
              },
            });
            return new Response(stream, {
              status: 200,
              headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
            });
          }

          return originalFetch(input, init);
        };
      },
      { targetChatId: chatId, targetConvUuid: convUuid },
    );

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto(`/chat/${chatId}`);

    await expect(page.getByText('Loading conversation…')).toBeVisible();
    await expect
      .poll(() =>
        page.evaluate(() =>
          (window as unknown as { __isSlowGetStarted: () => boolean }).__isSlowGetStarted(),
        ),
      )
      .toBe(true);

    // Submit a new turn while loadConversation GET is still pending
    await page.getByLabel('Prompt').fill('Pending turn during slow GET');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(page.getByRole('log').getByText('Pending turn during slow GET')).toBeVisible();

    // Now resolve the slow GET with earlier server messages
    await page.evaluate(() => {
      (window as unknown as { __resolveSlowGet: () => void }).__resolveSlowGet();
    });

    const chatLog = page.getByRole('log');
    await expect(chatLog.getByText('Earlier server question')).toBeVisible();
    await expect(chatLog.getByText('Earlier server answer')).toBeVisible();
    await expect(chatLog.getByText('Pending turn during slow GET')).toBeVisible();
  });

  test('cancels active generation cleanly when clicking Stop generation', async ({ page }) => {
    await installBaseRoutes(page);

    await page.addInitScript(() => {
      const originalFetch = window.fetch.bind(window);
      let aborted = false;

      Object.assign(window, {
        __wasStopped: () => aborted,
      });

      window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        const method = (
          init?.method ?? (input instanceof Request ? input.method : 'GET')
        ).toUpperCase();

        if (url.includes('/api/v1/chat') && method === 'POST' && !url.includes('/capabilities')) {
          init?.signal?.addEventListener('abort', () => {
            aborted = true;
          });
          const stream = new ReadableStream<Uint8Array>({
            start(controller) {
              controller.enqueue(
                new TextEncoder().encode(
                  'event: token\ndata: {"token":"Partial answer before stop"}\n\n',
                ),
              );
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

    await page.getByLabel('Prompt').fill('Long answer to stop');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    const chatLog = page.getByRole('log');
    await expect(chatLog.getByText('Long answer to stop')).toBeVisible();
    await expect(chatLog.getByText('Partial answer before stop')).toBeVisible();

    await page.getByRole('button', { name: 'Stop generation' }).click();
    await expect(page.getByRole('button', { name: 'Stop generation' })).toHaveCount(0);
    await expect(chatLog.getByText('Long answer to stop')).toBeVisible();
    await expect(chatLog.getByText('Partial answer before stop')).toBeVisible();

    const stopped = await page.evaluate(() =>
      (window as unknown as { __wasStopped: () => boolean }).__wasStopped(),
    );
    expect(stopped).toBe(true);
  });

  test('preserves unaccepted draft and shows auth-expired banner on 401 refresh failure', async ({
    page,
  }) => {
    let allowRefresh = true;
    await installBaseRoutes(page, { onRefresh: () => allowRefresh });

    await page.route('**/api/v1/chat', async (route) => {
      allowRefresh = false;
      await route.fulfill({ status: 401, json: { detail: 'Access token expired' } });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    const promptInput = page.getByRole('textbox', { name: 'Prompt' });
    await expect(promptInput).toBeVisible();
    await promptInput.fill('Draft preserved after 401');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    await expect(page.getByTestId('auth-expired-banner')).toHaveText(AUTH_EXPIRED_MESSAGE);
    await expect(page.getByTestId('auth-expired-draft')).toContainText('Draft preserved after 401');
  });

  test('restores draft into composer on pre-accept HTTP 500 error', async ({ page }) => {
    await installBaseRoutes(page);

    await page.route('**/api/v1/chat', async (route) => {
      await route.fulfill({
        status: 500,
        headers: { 'Content-Type': 'application/json' },
        json: { detail: 'Server temporarily unavailable' },
      });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    const promptInput = page.getByRole('textbox', { name: 'Prompt' });
    await promptInput.fill('Recover this 500 draft');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    await expect(promptInput).toHaveValue('Recover this 500 draft');
    await expect(page.getByText('Server temporarily unavailable').first()).toBeVisible();
  });

  test('keeps user message visible with working Retry button on accepted mid-stream failure', async ({
    page,
  }) => {
    await installBaseRoutes(page);
    let chatAttempt = 0;

    await page.route('**/api/v1/chat', async (route) => {
      chatAttempt += 1;
      if (chatAttempt === 1) {
        // Accepted 200 OK SSE ending with immediate empty EOF
        await route.fulfill({
          status: 200,
          headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
          body: '',
        });
        return;
      }
      const sse = [
        'event: token\ndata: {"token":"Recovered response after retry."}\n\n',
        'event: done\ndata: {"conversation_id":"conv_retry_1","status":"completed"}\n\n',
      ].join('');
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
        body: sse,
      });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    await page.getByLabel('Prompt').fill('Retryable prompt');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    const chatLog = page.getByRole('log');
    await expect(chatLog.getByText('Retryable prompt')).toBeVisible();
    await expect(chatLog.getByTestId('user-turn-error')).toContainText(EMPTY_STREAM_ERROR_MESSAGE);

    await chatLog.getByRole('button', { name: /Retry/i }).click();
    await expect(chatLog.getByText('Recovered response after retry.')).toBeVisible();
    await expect(chatLog.getByTestId('user-turn-error')).toHaveCount(0);
    expect(chatAttempt).toBe(2);
  });

  test('clears streaming lock on mid-stream /chat -> /triage -> /chat navigation', async ({
    page,
  }) => {
    await installBaseRoutes(page);

    await page.addInitScript(() => {
      const originalFetch = window.fetch.bind(window);
      let callCount = 0;

      window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        const method = (
          init?.method ?? (input instanceof Request ? input.method : 'GET')
        ).toUpperCase();

        if (url.includes('/api/v1/chat') && method === 'POST' && !url.includes('/capabilities')) {
          callCount += 1;
          if (callCount === 1) {
            const stream = new ReadableStream<Uint8Array>({
              start(controller) {
                controller.enqueue(
                  new TextEncoder().encode(
                    'event: status\ndata: {"stage":"retrieving","message":"Searching saved knowledge..."}\n\n',
                  ),
                );
              },
            });
            return new Response(stream, {
              status: 200,
              headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
            });
          }

          const sse = [
            'event: token\ndata: {"token":"Fresh post-navigation answer."}\n\n',
            'event: done\ndata: {"conversation_id":"conv_nav_2","status":"completed"}\n\n',
          ].join('');
          return new Response(sse, {
            status: 200,
            headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
          });
        }

        return originalFetch(input, init);
      };
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    await page.getByLabel('Prompt').fill('Navigate away mid-stream');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(page.getByRole('button', { name: 'Stop generation' })).toBeVisible();

    await page.getByRole('link', { name: 'Dead reports triage' }).click();
    await expect(page).toHaveURL(/\/triage$/);

    await page.getByRole('link', { name: 'New chat' }).click();
    await expect(page).toHaveURL(/\/chat$/);

    // Must NOT be wedged in isStreaming=true
    await expect(page.getByRole('button', { name: 'Stop generation' })).toHaveCount(0);

    await page.getByLabel('Prompt').fill('Post-navigation question');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(page.getByRole('log').getByText('Fresh post-navigation answer.')).toBeVisible();
  });

  test('renders automatic labeled general fallback with Outside your notes badge and zero citations', async ({
    page,
  }) => {
    await installBaseRoutes(page);

    await page.route('**/api/v1/chat', async (route) => {
      const sse = [
        'event: intent\ndata: {"intent":"general_question","response_mode":"grounded","knowledge_status":"general_fallback","outside_notes":true,"show_progress":false}\n\n',
        'event: token\ndata: {"token":"Quicksort averages O(n log n) time."}\n\n',
        'event: citation\ndata: {"item_id":"mem_hidden","chunk_id":"chk_hidden","title":"Hidden Source","snippet":"Must stay hidden"}\n\n',
        'event: done\ndata: {"conversation_id":"conv_fb_1","status":"completed","knowledge_status":"general_fallback","outside_notes":true}\n\n',
      ].join('');
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
        body: sse,
      });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    await page.getByLabel('Prompt').fill('What is quicksort average complexity?');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    const chatLog = page.getByRole('log');
    await expect(chatLog.getByTestId('outside-notes-badge')).toHaveText('Outside your notes');
    await expect(chatLog.getByTestId('outside-notes-notice')).toHaveText(
      'I didn’t find this in your saved knowledge.',
    );
    await expect(chatLog.getByText('Quicksort averages O(n log n) time.')).toBeVisible();
    await expect(chatLog.getByText('Hidden Source')).toHaveCount(0);
    await expect(chatLog.getByText('Verified response')).toHaveCount(0);
  });

  test('retains user bubble and partial reply on mid-stream interruption and allows retry', async ({
    page,
  }) => {
    await installBaseRoutes(page);

    await page.addInitScript(() => {
      const originalFetch = window.fetch.bind(window);
      let attempt = 0;

      Object.assign(window, {
        __streamInterruptAttempts: () => attempt,
      });

      window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        const method = (
          init?.method ?? (input instanceof Request ? input.method : 'GET')
        ).toUpperCase();

        if (url.includes('/api/v1/chat') && method === 'POST' && !url.includes('/capabilities')) {
          attempt += 1;
          if (attempt === 1) {
            const stream = new ReadableStream<Uint8Array>({
              start(controller) {
                controller.enqueue(
                  new TextEncoder().encode(
                    'event: conversation\ndata: {"conversation_id":"conv_int_1","chat_id":"44444444444444444444444444444444"}\n\n',
                  ),
                );
                controller.enqueue(
                  new TextEncoder().encode('event: token\ndata: {"token":"Partial chunk "}\n\n'),
                );
                setTimeout(() => {
                  controller.error(new TypeError('network error: stream interrupted'));
                }, 40);
              },
            });
            return new Response(stream, {
              status: 200,
              headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
            });
          }

          const sse = [
            'event: conversation\ndata: {"conversation_id":"conv_int_1","chat_id":"44444444444444444444444444444444"}\n\n',
            'event: token\ndata: {"token":"Recovered full answer after interruption."}\n\n',
            'event: done\ndata: {"conversation_id":"conv_int_1","chat_id":"44444444444444444444444444444444","status":"completed"}\n\n',
          ].join('');
          return new Response(sse, {
            status: 200,
            headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
          });
        }

        return originalFetch(input, init);
      };
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    await page.getByLabel('Prompt').fill('Interrupt me mid-stream');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    const chatLog = page.getByRole('log');
    await expect(chatLog.getByText('Interrupt me mid-stream')).toBeVisible();
    await expect(chatLog.getByText('Partial chunk')).toBeVisible();
    await expect(chatLog.getByTestId('user-turn-error')).toContainText(
      'network error: stream interrupted',
    );
    await expect(page.getByRole('button', { name: 'Stop generation' })).toHaveCount(0);

    await chatLog.getByRole('button', { name: /Retry/i }).click();
    await expect(chatLog.getByText('Recovered full answer after interruption.')).toBeVisible();
    await expect(chatLog.getByTestId('user-turn-error')).toHaveCount(0);

    const attempts = await page.evaluate(() =>
      (
        window as unknown as { __streamInterruptAttempts: () => number }
      ).__streamInterruptAttempts(),
    );
    expect(attempts).toBe(2);
  });

  test('upload in chat transitions /chat -> /chat/[id] via router.replace and keeps user bubble and draft visible', async ({
    page,
  }) => {
    const uploadConvUuid = '55555555-5555-5555-5555-555555555555';
    const uploadChatId = '55555555555555555555555555555555';
    const draftId = 'ing_chat_transition_1';
    let conversationGetCalls = 0;

    await installBaseRoutes(page);

    await page.route(`**/api/v1/conversations/${uploadChatId}`, async (route) => {
      conversationGetCalls += 1;
      await route.fulfill({
        json: {
          id: uploadConvUuid,
          chat_id: uploadChatId,
          title: 'Upload transition chat',
          timestamp: '2026-12-25T10:00:00Z',
          messages: [],
          ingests: [],
        },
      });
    });

    await page.route('**/api/v1/ingest', async (route) => {
      if (route.request().method() === 'POST') {
        await route.fulfill({
          status: 202,
          json: {
            batch_id: 'batch_transition_1',
            rejected_files: [],
            items: [
              {
                ingest_id: draftId,
                job_id: 'job_transition_1',
                status: 'AWAITING_REVIEW',
                review_revision: 1,
                display_stage: 'Review',
                display_message: 'Review extracted details before saving',
                can_review: true,
                can_retry: false,
                conversation_id: uploadConvUuid,
                chat_id: uploadChatId,
                source_kind: 'pasted_text',
                source_filename: null,
              },
            ],
          },
        });
        return;
      }
      await route.fulfill({ json: { items: [] } });
    });

    await page.route(`**/api/v1/ingest/${draftId}`, async (route) => {
      await route.fulfill({
        json: {
          ingest_id: draftId,
          status: 'AWAITING_REVIEW',
          review_revision: 1,
          conversation_id: uploadConvUuid,
          chat_id: uploadChatId,
          display_stage: 'Review',
          display_message: 'Review extracted details before saving',
          can_review: true,
          can_retry: false,
          title: 'Architecture Note Draft',
          summary: 'Draft summary kept visible after transition.',
          topics: ['routing'],
          entities: [],
          claims: ['Router replace preserves live state.'],
          sources: [],
          extracted_text_preview: 'Important architecture note',
          warnings: [],
          conflicts: [],
          failure: null,
          created_at: '2026-12-25T10:00:00Z',
          updated_at: '2026-12-25T10:00:00Z',
        },
      });
    });

    // Hold Turn 1 SSE open without emitting `conversation` yet so user bubble is live during upload transition
    await page.addInitScript(() => {
      const originalFetch = window.fetch.bind(window);
      window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        const method = (
          init?.method ?? (input instanceof Request ? input.method : 'GET')
        ).toUpperCase();

        if (url.includes('/api/v1/chat') && method === 'POST' && !url.includes('/capabilities')) {
          const stream = new ReadableStream<Uint8Array>({
            start() {
              // Keep open until after upload transition completes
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

    const promptInput = page.getByRole('textbox', { name: 'Prompt' });
    await promptInput.fill('Pending user bubble before upload');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(
      page.getByRole('log').getByText('Pending user bubble before upload'),
    ).toBeVisible();

    // Submit an upload note in the same chat before Turn 1 returns a conversation ID
    await promptInput.fill('/upload Important architecture note');
    await promptInput.press('Enter');

    await expect(page).toHaveURL(new RegExp(`/chat/${uploadChatId}$`));
    await expect(
      page.getByRole('log').getByText('Pending user bubble before upload'),
    ).toBeVisible();
    await expect(page.getByText('Important architecture note')).toBeVisible();
    expect(conversationGetCalls).toBe(0);
  });

  test('supports back/forward navigation across conversations and avoids duplicate /chat history entry', async ({
    page,
  }) => {
    const convAId = '66666666-6666-6666-6666-666666666666';
    const chatAId = '66666666666666666666666666666666';
    const convBId = '77777777-7777-7777-7777-777777777777';
    const chatBId = '77777777777777777777777777777777';
    const convNewId = '88888888-8888-8888-8888-888888888888';
    const chatNewId = '88888888888888888888888888888888';

    await installBaseRoutes(page, {
      conversations: [
        {
          id: convAId,
          chat_id: chatAId,
          title: 'Thread Alpha',
          timestamp: '2026-12-25T09:00:00Z',
          messages: [
            {
              id: 'a1',
              role: 'user',
              content: 'Alpha question',
              timestamp: '2026-12-25T09:00:00Z',
            },
            {
              id: 'a2',
              role: 'assistant',
              content: 'Alpha answer',
              timestamp: '2026-12-25T09:00:01Z',
            },
          ],
        },
        {
          id: convBId,
          chat_id: chatBId,
          title: 'Thread Beta',
          timestamp: '2026-12-25T09:10:00Z',
          messages: [
            {
              id: 'b1',
              role: 'user',
              content: 'Beta question',
              timestamp: '2026-12-25T09:10:00Z',
            },
            {
              id: 'b2',
              role: 'assistant',
              content: 'Beta answer',
              timestamp: '2026-12-25T09:10:01Z',
            },
          ],
        },
      ],
    });

    await page.route('**/api/v1/chat', async (route) => {
      const sse = [
        `event: conversation\ndata: {"conversation_id":"${convNewId}","chat_id":"${chatNewId}"}\n\n`,
        'event: token\ndata: {"token":"Replaced history answer"}\n\n',
        `event: done\ndata: {"conversation_id":"${convNewId}","chat_id":"${chatNewId}","status":"completed"}\n\n`,
      ].join('');
      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
        body: sse,
      });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/triage');
    await page.getByRole('link', { name: 'New chat' }).click();
    await expect(page).toHaveURL(/\/chat$/);

    // Turn 1 uses router.replace so /chat should NOT remain as an extra entry before /chat/<chatNewId>
    await page.getByLabel('Prompt').fill('Check replace history');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(page).toHaveURL(new RegExp(`/chat/${chatNewId}$`));
    await expect(page.getByRole('log').getByText('Replaced history answer')).toBeVisible();

    await page.goBack();
    await expect(page).toHaveURL(/\/triage$/);

    // Navigate between two persisted threads and verify back/forward restores each thread cleanly
    await page.goto(`/chat/${chatAId}`);
    await expect(page.getByRole('log').getByText('Alpha answer')).toBeVisible();

    const expandBtn = page.getByRole('button', { name: 'Expand sidebar' });
    if (await expandBtn.isVisible().catch(() => false)) {
      await expandBtn.click();
    }
    await page.getByText('Thread Beta').click();
    await expect(page).toHaveURL(new RegExp(`/chat/${chatBId}$`));
    await expect(page.getByRole('log').getByText('Beta answer')).toBeVisible();

    await page.goBack();
    await expect(page).toHaveURL(new RegExp(`/chat/${chatAId}$`));
    await expect(page.getByRole('log').getByText('Alpha answer')).toBeVisible();

    await page.goForward();
    await expect(page).toHaveURL(new RegExp(`/chat/${chatBId}$`));
    await expect(page.getByRole('log').getByText('Beta answer')).toBeVisible();
  });
});
