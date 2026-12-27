import { expect, test, type Page } from '@playwright/test';

interface CapturedChatRequest {
  query?: string;
  conversation_id?: string;
  temporary?: boolean;
  history?: Array<{
    role: string;
    content: string;
    retrieval_metadata?: Record<string, unknown>;
  }>;
}

const SESSION_PAYLOAD = {
  access_token: 'e2e.v2.chat.jwt',
  token_type: 'bearer',
  expires_in: 900,
  user: {
    id: 'usr_v2_e2e',
    email: 'owner@wikime.dev',
    display_name: 'WikiMe Owner',
  },
  workspace: {
    id: 'ws_v2_e2e',
    org_id: 'org_v2_e2e',
    name: 'Personal',
    role: 'owner',
  },
};

async function installBaseMocks(
  page: Page,
  options?: {
    onConversationMutation?: (method: string, url: string) => void;
    onEvidenceRequest?: (url: string) => void;
  },
) {
  await page.route('**/api/v1/auth/**', async (route) => {
    const url = new URL(route.request().url());
    const method = route.request().method();

    if (url.pathname.endsWith('/refresh') && method === 'POST') {
      await route.fulfill({ json: SESSION_PAYLOAD });
      return;
    }
    if (url.pathname.endsWith('/me') && method === 'GET') {
      await route.fulfill({ json: SESSION_PAYLOAD });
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
    await route.fulfill({ json: SESSION_PAYLOAD });
  });

  await page.route('**/api/v1/chat/capabilities', async (route) => {
    await route.fulfill({
      json: {
        default_model_profile: 'everyday',
        default_effort: 'low',
        models: [
          { id: 'everyday', label: 'Nemotron 3.5 Lightning 30B', available: true },
          { id: 'reasoning', label: 'Nemotron 3.5 Super VL 120B', available: true },
        ],
      },
    });
  });

  await page.route('**/api/v1/conversations**', async (route) => {
    const method = route.request().method();
    if (method !== 'GET') {
      options?.onConversationMutation?.(method, route.request().url());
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

  await page.route('**/api/v1/usage/tokens**', async (route) => {
    await route.fulfill({
      json: {
        window_days: 365,
        total_tokens: 1200,
        prompt_tokens: 800,
        completion_tokens: 400,
        windows: [],
      },
    });
  });

  await page.route('**/api/v1/memories/*/evidence/*', async (route) => {
    const rawUrl = route.request().url();
    const url = new URL(rawUrl);
    options?.onEvidenceRequest?.(rawUrl);

    if (url.pathname.includes('/memories/mem_vault_1/evidence/ev_vault_1')) {
      await route.fulfill({
        status: 200,
        json: {
          item_id: 'mem_vault_1',
          evidence_id: 'ev_vault_1',
          excerpt:
            'Production OCI Vault secret rotation uses oci-secret-add from an authorized laptop session and verifies on alpha-home-01 with --check-only.',
          contextual_prefix: 'Runbook: Production Vault Rotation',
          revision_number: 4,
          version_number: 2,
          source_revision_id: 'rev_vault_4',
          source_created_at: '2026-12-10T11:30:00Z',
          section_heading_path: ['Authentication', 'OCI Vault', 'Secret Rotation'],
          assertions: [
            {
              assertion_id: 'asrt_vault_1',
              text: 'Production secrets live in OCI Vault alpha-vault-01 and rotate via oci-secret-add.',
              verification_status: 'VERIFIED',
            },
          ],
          is_historical: false,
          available: true,
        },
      });
      return;
    }

    if (url.pathname.includes('/memories/mem_deleted_2/evidence/ev_missing_2')) {
      await route.fulfill({
        status: 404,
        json: {
          detail: {
            code: 'EVIDENCE_UNAVAILABLE',
            message: 'Evidence record no longer exists.',
          },
        },
      });
      return;
    }

    await route.fulfill({ status: 404, json: { detail: 'Not found' } });
  });
}

test.describe('Phase 11 Stage 11.1 — V2 Chat & Knowledge UX E2E (Mocked)', () => {
  test('Hinglish clarification continuation via keyboard, staged verification, partial/conflict callouts, and backend evidence inspection', async ({
    page,
  }) => {
    test.setTimeout(60_000);

    const capturedChatBodies: CapturedChatRequest[] = [];
    const requestedEvidenceUrls: string[] = [];

    await installBaseMocks(page, {
      onEvidenceRequest: (url) => requestedEvidenceUrls.push(url),
    });

    // Controlled staged SSE stream for the post-clarification follow-up turn,
    // plus immediate SSE stream for the initial Hinglish clarification turn.
    await page.addInitScript(() => {
      const originalFetch = window.fetch.bind(window);
      const waiters: Array<() => void> = [];

      Object.assign(window, {
        __useStagedFollowupSse: false,
        __advanceV2Sse: () => {
          const next = waiters.shift();
          if (next) next();
        },
      });

      const waitForNextStep = () =>
        new Promise<void>((resolve) => {
          waiters.push(() => {
            window.setTimeout(resolve, 40);
          });
        });

      window.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
        const url =
          typeof input === 'string' ? input : input instanceof URL ? input.toString() : input.url;
        const method = (
          init?.method ?? (input instanceof Request ? input.method : 'GET')
        ).toUpperCase();

        if (
          url.includes('/api/v1/chat') &&
          method === 'POST' &&
          (window as unknown as { __useStagedFollowupSse?: boolean }).__useStagedFollowupSse
        ) {
          const rawBody = typeof init?.body === 'string' ? init.body : '{}';
          (window as unknown as { __stagedChatPayload?: unknown }).__stagedChatPayload =
            JSON.parse(rawBody);

          const encoder = new TextEncoder();
          const stream = new ReadableStream<Uint8Array>({
            async start(controller) {
              await waitForNextStep();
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

              await waitForNextStep();
              controller.enqueue(
                encoder.encode(
                  'event: status\ndata: {"stage":"retrieving","message":"Retrieving saved knowledge..."}\n\n',
                ),
              );

              await waitForNextStep();
              controller.enqueue(
                encoder.encode(
                  'event: status\ndata: {"stage":"checking_evidence","message":"Checking evidence sufficiency..."}\n\n',
                ),
              );

              await waitForNextStep();
              controller.enqueue(
                encoder.encode(
                  'event: status\ndata: {"stage":"generating","message":"Drafting grounded answer..."}\n\n',
                ),
              );

              await waitForNextStep();
              controller.enqueue(
                encoder.encode(
                  'event: status\ndata: {"stage":"verifying","message":"Verifying citations and accuracy..."}\n\n',
                ),
              );

              await waitForNextStep();
              controller.enqueue(
                encoder.encode(
                  'event: token\ndata: {"token":"Production OCI Vault secrets `oci-secret-add` se rotate hote hain aur `alpha-home-01` par `--check-only` se verify hote hain."}\n\n',
                ),
              );

              await waitForNextStep();
              controller.enqueue(
                encoder.encode(
                  `event: citation\ndata: ${JSON.stringify({
                    label: 'E1',
                    item_id: 'mem_vault_1',
                    chunk_id: 'ev_vault_1',
                    evidence_id: 'ev_vault_1',
                    version_id: 'ver_2',
                    source_revision_id: 'rev_vault_4',
                    title: 'OCI Vault Rotation Runbook',
                    filename: 'rotate-secret.md',
                    page_number: 1,
                    snippet: 'Initial snippet before backend evidence inspection.',
                    rerank_score: 0.94,
                    similarity: 0.91,
                    claim_ids: ['C1'],
                  })}\n\n`,
                ),
              );
              controller.enqueue(
                encoder.encode(
                  `event: citation\ndata: ${JSON.stringify({
                    label: 'E2',
                    item_id: 'mem_deleted_2',
                    chunk_id: 'ev_missing_2',
                    evidence_id: 'ev_missing_2',
                    title: 'Old Staging Rotation Note',
                    filename: 'old-staging.md',
                    snippet: 'Legacy note snippet.',
                    similarity: 0.79,
                  })}\n\n`,
                ),
              );
              controller.enqueue(
                encoder.encode(
                  `event: citation\ndata: ${JSON.stringify({
                    label: 'E3',
                    item_id: 'mem_revoked_3',
                    chunk_id: 'ev_revoked_3',
                    title: 'Confidential Key Memo',
                    snippet: 'Must remain hidden when source_unavailable is true.',
                    similarity: 0.98,
                    source_unavailable: true,
                    reason: 'This source was deleted from your workspace.',
                  })}\n\n`,
                ),
              );
              controller.enqueue(
                encoder.encode(
                  `event: done\ndata: ${JSON.stringify({
                    conversation_id: 'conv_v2_clarify_1',
                    message_id: 'msg_v2_2',
                    status: 'completed',
                    snapshot_disclaimer:
                      'Grounded in verified snapshot checked at 2026-12-14T18:40:00Z.',
                    retrieval_metadata: {
                      outcome: 'partial',
                      missing_information: ['DR region Vault compartment OCID'],
                      conflicts: [
                        'Legacy note states 30 days TTL; current runbook states 90 days TTL.',
                      ],
                    },
                  })}\n\n`,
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

    await page.route('**/api/v1/chat', async (route) => {
      const body = route.request().postDataJSON() as CapturedChatRequest;
      capturedChatBodies.push(body);

      const sse = [
        'event: status\ndata: {"stage":"understanding","message":"Understanding your question..."}\n\n',
        `event: clarification\ndata: ${JSON.stringify({
          request_id: 'clr_hinglish_1',
          question: 'Aap kis environment ke Vault secret rotation ke baare mein pooch rahe hain?',
          options: ['Production alpha-home-01', 'Staging sandbox'],
        })}\n\n`,
        'event: done\ndata: {"conversation_id":"conv_v2_clarify_1","finish_reason":"clarification"}\n\n',
      ].join('');

      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
        body: sse,
      });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    const promptInput = page.getByLabel('Prompt');
    await expect(promptInput).toBeVisible();

    // 1. Submit ambiguous Hinglish query -> receives understanding + clarification + done(finish_reason="clarification")
    await promptInput.fill('Vault secret kaise rotate karte hain?');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    const chatLog = page.getByRole('log');
    await expect(chatLog.getByText('Clarification needed')).toBeVisible();
    await expect(
      chatLog.getByText(
        'Aap kis environment ke Vault secret rotation ke baare mein pooch rahe hain?',
      ),
    ).toBeVisible();

    const prodOptionBtn = chatLog.getByRole('button', { name: 'Production alpha-home-01' });
    await expect(prodOptionBtn).toBeVisible();
    expect(capturedChatBodies).toHaveLength(1);
    expect(capturedChatBodies[0].query).toBe('Vault secret kaise rotate karte hain?');

    // Enable staged SSE for the follow-up continuation turn, then trigger option via keyboard Enter
    await page.evaluate(() => {
      (window as unknown as { __useStagedFollowupSse: boolean }).__useStagedFollowupSse = true;
    });

    await prodOptionBtn.focus();
    await expect(prodOptionBtn).toBeFocused();
    await page.keyboard.press('Enter');

    // Progress sequentially through all 5 v2 pipeline stages
    const stepUnderstanding = chatLog
      .locator('[data-slot="thought-chain-step"]')
      .filter({ hasText: 'Understanding your question' });
    const stepRetrieving = chatLog
      .locator('[data-slot="thought-chain-step"]')
      .filter({ hasText: 'Checking your saved knowledge' });
    const stepCheckingEvidence = chatLog
      .locator('[data-slot="thought-chain-step"]')
      .filter({ hasText: 'Checking evidence sufficiency' });
    const stepGenerating = chatLog
      .locator('[data-slot="thought-chain-step"]')
      .filter({ hasText: 'Preparing your answer' });
    const stepVerifying = chatLog
      .locator('[data-slot="thought-chain-step"]')
      .filter({ hasText: 'Verifying answer' });

    const advance = async () => {
      await page.evaluate(() => {
        (window as unknown as { __advanceV2Sse: () => void }).__advanceV2Sse();
      });
    };

    await advance();
    await expect(stepUnderstanding).toHaveAttribute('data-status', 'active');

    await advance();
    await expect(stepUnderstanding).toHaveAttribute('data-status', 'done');
    await expect(stepRetrieving).toHaveAttribute('data-status', 'active');

    await advance();
    await expect(stepRetrieving).toHaveAttribute('data-status', 'done');
    await expect(stepCheckingEvidence).toHaveAttribute('data-status', 'active');

    await advance();
    await expect(stepCheckingEvidence).toHaveAttribute('data-status', 'done');
    await expect(stepGenerating).toHaveAttribute('data-status', 'active');

    await advance();
    await expect(stepGenerating).toHaveAttribute('data-status', 'done');
    await expect(stepVerifying).toHaveAttribute('data-status', 'active');
    await expect(
      chatLog.getByText('Checking accuracy and citations before displaying'),
    ).toBeVisible();

    // Token arrival shows "Verified response" pill and approved answer text
    await advance();
    await expect(chatLog.getByText('Verified response')).toBeVisible();
    await expect(chatLog.getByText(/Production OCI Vault secrets/i).first()).toBeVisible();

    // Citations + done event commit the turn with partial/conflict/snapshot callouts
    await advance();
    await expect(chatLog.locator('[data-slot="thought-chain"]')).toHaveCount(0);
    await expect(chatLog.locator('.wm-spin-750')).toHaveCount(0);

    await expect(chatLog.getByText('Partial answer')).toBeVisible();
    await expect(chatLog.getByText('Missing from saved knowledge')).toBeVisible();
    await expect(chatLog.getByText('DR region Vault compartment OCID')).toBeVisible();
    await expect(chatLog.getByText('Source disagreements')).toBeVisible();
    await expect(
      chatLog.getByText('Legacy note states 30 days TTL; current runbook states 90 days TTL.'),
    ).toBeVisible();
    await expect(
      chatLog.getByText('Grounded in verified snapshot checked at 2026-12-14T18:40:00Z.'),
    ).toBeVisible();

    // Verify follow-up payload carried the conversation_id from clarification done event
    const stagedPayload = await page.evaluate(
      () =>
        (window as unknown as { __stagedChatPayload?: CapturedChatRequest }).__stagedChatPayload,
    );
    expect(stagedPayload?.query).toBe('Production alpha-home-01');
    expect(stagedPayload?.conversation_id).toBe('conv_v2_clarify_1');

    // 2. Backend Evidence Inspection & Honest Unavailable State
    // Card 1: Expand and click "Inspect evidence" -> backend populates excerpt, revision, assertions
    const firstCitationBtn = chatLog.getByRole('button', {
      name: /OCI Vault Rotation Runbook/i,
    });
    await expect(firstCitationBtn).toBeVisible();
    await firstCitationBtn.click();
    await expect(
      chatLog.getByText('Initial snippet before backend evidence inspection.'),
    ).toBeVisible();

    await chatLog
      .getByRole('button', { name: /Inspect evidence/i })
      .first()
      .click();
    await expect(
      chatLog.getByText(
        'Production OCI Vault secret rotation uses oci-secret-add from an authorized laptop session and verifies on alpha-home-01 with --check-only.',
      ),
    ).toBeVisible();
    await expect(chatLog.getByText('Authentication › OCI Vault › Secret Rotation')).toBeVisible();
    await expect(chatLog.getByText('Revision 4')).toBeVisible();
    await expect(chatLog.getByText('v2')).toBeVisible();
    await expect(chatLog.getByText('Linked assertions')).toBeVisible();
    await expect(
      chatLog.getByText(
        'Production secrets live in OCI Vault alpha-vault-01 and rotate via oci-secret-add.',
      ),
    ).toBeVisible();
    expect(
      requestedEvidenceUrls.some((u) =>
        u.includes('/api/v1/memories/mem_vault_1/evidence/ev_vault_1'),
      ),
    ).toBe(true);

    // Card 2: Expand and click "Inspect evidence" -> 404 EVIDENCE_UNAVAILABLE honest UI
    const secondCitationBtn = chatLog.getByRole('button', {
      name: /Old Staging Rotation Note/i,
    });
    await secondCitationBtn.click();
    await chatLog
      .getByRole('button', { name: /Inspect evidence/i })
      .first()
      .click();
    await expect(chatLog.getByText('Source evidence is unavailable or deleted.')).toBeVisible();

    // Card 3: source_unavailable=true hides private title/snippet and shows "Source removed or inaccessible"
    await expect(chatLog.getByText('Confidential Key Memo')).toHaveCount(0);
    await expect(
      chatLog.getByText('Must remain hidden when source_unavailable is true.'),
    ).toHaveCount(0);
    const unavailableBtn = chatLog.getByRole('button', {
      name: /Source removed or inaccessible/i,
    });
    await expect(unavailableBtn).toBeVisible();
    await unavailableBtn.click();
    await expect(chatLog.getByText('This source was deleted from your workspace.')).toBeVisible();
  });

  test('KNOWLEDGE_CHANGED error recovery, mobile clarification layout, and Temporary chat mode isolation', async ({
    page,
  }) => {
    test.setTimeout(60_000);

    const capturedChatBodies: CapturedChatRequest[] = [];
    const conversationMutations: Array<{ method: string; url: string }> = [];

    await installBaseMocks(page, {
      onConversationMutation: (method, url) => conversationMutations.push({ method, url }),
    });

    await page.route('**/api/v1/chat', async (route) => {
      const body = route.request().postDataJSON() as CapturedChatRequest;
      capturedChatBodies.push(body);
      const query = (body.query ?? '').toLowerCase();

      if (query.includes('stale')) {
        const sse = [
          'event: status\ndata: {"stage":"checking_evidence","message":"Checking evidence sufficiency..."}\n\n',
          `event: error\ndata: ${JSON.stringify({
            code: 'KNOWLEDGE_CHANGED',
            message:
              'Your saved knowledge changed while preparing this answer. Retry your question to answer from the latest saved notes.',
          })}\n\n`,
          'event: done\ndata: {"status":"error","error_code":"KNOWLEDGE_CHANGED"}\n\n',
        ].join('');

        await route.fulfill({
          status: 200,
          headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
          body: sse,
        });
        return;
      }

      if (query.includes('deployment')) {
        const sse = [
          'event: status\ndata: {"stage":"understanding","message":"Understanding your question..."}\n\n',
          `event: clarification\ndata: ${JSON.stringify({
            request_id: 'clr_temp_mobile_1',
            question: 'Kaunse service ka deployment check karna hai?',
            options: ['wikime-web', 'wikime-backend'],
          })}\n\n`,
          'event: done\ndata: {"conversation_id":"conv_should_not_persist","finish_reason":"clarification"}\n\n',
        ].join('');

        await route.fulfill({
          status: 200,
          headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
          body: sse,
        });
        return;
      }

      const sse = [
        'event: status\ndata: {"stage":"verifying","message":"Verifying citations and accuracy..."}\n\n',
        'event: token\ndata: {"token":"wikime-web Caddy aur pull-deploy.sh se deploy hota hai."}\n\n',
        'event: done\ndata: {"conversation_id":"conv_should_not_persist","snapshot_disclaimer":"Verified temporary snapshot.","retrieval_metadata":{"outcome":"verified"}}\n\n',
      ].join('');

      await route.fulfill({
        status: 200,
        headers: { 'Content-Type': 'text/event-stream; charset=utf-8' },
        body: sse,
      });
    });

    // Use mobile viewport (390x844) to verify mobile-friendly layout with zero horizontal overflow
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('/chat');

    const promptInput = page.getByLabel('Prompt');
    await expect(promptInput).toBeVisible();

    // 1. Trigger KNOWLEDGE_CHANGED SSE error -> honest retry guidance (not generic no-saved-knowledge)
    await promptInput.fill('Check stale vault note');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    const chatLog = page.getByRole('log');
    const errorAlert = chatLog.getByRole('alert');
    await expect(errorAlert).toBeVisible();
    await expect(errorAlert).toContainText(
      /Your saved knowledge changed while preparing this answer\. Retry your question/i,
    );
    await expect(chatLog).not.toContainText(/Nothing found in your saved knowledge/i);

    // 2. Toggle Temporary chat (incognito) and verify temporary + history isolation
    const tempChatBtn = page.getByRole('button', { name: 'Temporary chat' });
    await expect(tempChatBtn).toBeVisible();
    await tempChatBtn.click();
    await expect(page.getByText('Temporary chat — not saved to history')).toHaveCount(0);
    await expect(page.locator('[data-planetary-static="true"]')).toHaveAttribute(
      'data-planetary-mode',
      'temporary',
    );

    // Submit ambiguous query in Temporary mode -> clarification prompt
    await promptInput.fill('Deployment kaise hota hai?');
    await page.getByRole('button', { name: 'Send prompt' }).click();

    const tempOptionBtn = chatLog.getByRole('button', { name: 'wikime-web' });
    await expect(tempOptionBtn).toBeVisible();

    // Assert mobile viewport has zero horizontal overflow with clarification card visible
    const hasOverflowOnClarify = await page.evaluate(
      () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
    );
    expect(hasOverflowOnClarify).toBe(false);

    // Trigger clarification option on mobile (click) -> follow-up sends temporary:true & history
    await tempOptionBtn.click();

    await expect(
      chatLog.getByText('wikime-web Caddy aur pull-deploy.sh se deploy hota hai.').first(),
    ).toBeVisible();
    await expect(chatLog.getByText('Verified temporary snapshot.')).toBeVisible();

    // Verify request payloads for temporary clarification + follow-up
    expect(capturedChatBodies.length).toBeGreaterThanOrEqual(3);
    const tempInitialReq = capturedChatBodies[1];
    const tempFollowupReq = capturedChatBodies[2];

    expect(tempInitialReq.temporary).toBe(true);
    expect(tempInitialReq.conversation_id).toBeUndefined();

    expect(tempFollowupReq.temporary).toBe(true);
    expect(tempFollowupReq.conversation_id).toBeUndefined();
    expect(tempFollowupReq.query).toBe('wikime-web');
    expect(Array.isArray(tempFollowupReq.history)).toBe(true);
    expect(
      tempFollowupReq.history?.some(
        (turn) =>
          turn.role === 'assistant' &&
          turn.retrieval_metadata?.interaction_kind === 'clarification',
      ),
    ).toBe(true);
    expect(
      tempFollowupReq.history?.some(
        (turn) => turn.role === 'user' && turn.content === 'Deployment kaise hota hai?',
      ),
    ).toBe(true);

    // Verify zero saved conversation mutations occurred
    expect(conversationMutations).toHaveLength(0);
  });
});
