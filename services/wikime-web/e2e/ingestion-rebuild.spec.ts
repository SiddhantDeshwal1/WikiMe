import { expect, test, type Page } from '@playwright/test';

const SESSION_PAYLOAD = {
  access_token: 'e2e.v1053.ingest.jwt',
  token_type: 'bearer',
  expires_in: 900,
  user: {
    id: 'usr_v1053_ingest',
    email: 'owner@wikime.dev',
    display_name: 'Ingest Tester',
    preferred_model_profile: 'everyday',
    preferred_effort_everyday: 'low',
    preferred_effort_reasoning: 'high',
  },
  workspace: {
    id: 'ws_v1053_ingest',
    org_id: 'org_v1053_ingest',
    name: 'Personal',
    role: 'owner',
  },
};

function buildBaseDraft(overrides: Record<string, unknown> = {}) {
  return {
    ingest_id: 'ing_v1053',
    item_id: null,
    status: 'AWAITING_REVIEW',
    source_state: 'needs_review',
    review_revision: 1,
    title: 'Q1 Architecture Notes',
    summary: 'Notes covering retrieval and indexing.',
    topics: ['postgres'],
    suggested_tags: ['postgres', 'search'],
    entities: ['WikiMe'],
    claims: ['Source text is searchable before enrichment finishes.'],
    sources: [
      {
        source_id: 'src_v1053_1',
        source_kind: 'file',
        original_filename: 'architecture.pdf',
        byte_size: 2048,
        page_count: 10,
        char_count: 1200,
        extraction_status: 'COMPLETED',
      },
    ],
    extracted_text_preview: 'Source text is searchable before enrichment finishes.',
    warnings: [],
    conflicts: [],
    failure: null,
    created_at: '2026-12-24T10:00:00Z',
    updated_at: '2026-12-24T10:00:05Z',
    ...overrides,
  };
}

async function installBaseRoutes(page: Page) {
  await page.route('**/api/v1/auth/**', async (route) => {
    const url = new URL(route.request().url());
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
}

test.describe('V1_053 Ingestion Rebuild E2E (Real Chromium)', () => {
  test('supports focused /upload view in both idle chat and active chat, restoring active messages on Cancel', async ({
    page,
  }) => {
    const activeConvId = '55555555-5555-5555-5555-555555555555';
    const activeChatId = '55555555555555555555555555555555';

    await installBaseRoutes(page);
    await page.route('**/api/v1/ingest**', async (route) => {
      await route.fulfill({ json: { items: [] } });
    });
    await page.route('**/api/v1/memories**', async (route) => {
      await route.fulfill({ json: { items: [], total: 0 } });
    });
    await page.route('**/api/v1/conversations**', async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith(`/${activeChatId}`) || path.endsWith(`/${activeConvId}`)) {
        await route.fulfill({
          json: {
            id: activeConvId,
            chat_id: activeChatId,
            title: 'Active Thread',
            timestamp: '2026-12-24T10:00:00Z',
            messages: [
              {
                id: 'act_1',
                role: 'user',
                content: 'Active question before upload',
                timestamp: '2026-12-24T10:00:00Z',
              },
              {
                id: 'act_2',
                role: 'assistant',
                content: 'Active answer before upload',
                timestamp: '2026-12-24T10:00:01Z',
              },
            ],
            ingests: [],
          },
        });
        return;
      }
      await route.fulfill({ json: { items: [] } });
    });

    await page.setViewportSize({ width: 1280, height: 800 });

    // 1. Idle chat /upload
    await page.goto('/chat');
    const promptInput = page.getByLabel('Prompt');
    await promptInput.fill('/upload');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(page.getByTestId('upload-entry-hint')).toBeVisible();
    await expect(page).toHaveURL(/\/chat$/);
    await page.getByRole('button', { name: 'Cancel' }).click();
    await expect(page.getByTestId('upload-entry-hint')).toHaveCount(0);

    // 2. Active chat /upload -> Cancel restores active messages
    await page.goto(`/chat/${activeChatId}`);
    await expect(page.getByText('Active answer before upload')).toBeVisible();
    await promptInput.fill('/upload');
    await page.getByRole('button', { name: 'Send prompt' }).click();
    await expect(page.getByTestId('upload-entry-hint')).toBeVisible();

    await page.getByRole('button', { name: 'Cancel' }).click();
    await expect(page.getByTestId('upload-entry-hint')).toHaveCount(0);
    await expect(page.getByText('Active question before upload')).toBeVisible();
    await expect(page.getByText('Active answer before upload')).toBeVisible();
  });

  test('surfaces rejected file cleanly on mixed valid + invalid multi-file drop without discarding valid file', async ({
    page,
  }) => {
    await installBaseRoutes(page);
    await page.route('**/api/v1/conversations**', async (route) => {
      await route.fulfill({ json: { items: [] } });
    });
    await page.route('**/api/v1/ingest**', async (route) => {
      await route.fulfill({ json: { items: [] } });
    });
    await page.route('**/api/v1/memories**', async (route) => {
      await route.fulfill({ json: { items: [], total: 0 } });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    const fileInput = page.locator('input[type="file"][aria-label="Attach files"]');
    await fileInput.setInputFiles([
      {
        name: 'valid-notes.md',
        mimeType: 'text/markdown',
        buffer: Buffer.from('# Valid note\nKeep this file.'),
      },
      {
        name: 'unsupported.exe',
        mimeType: 'application/octet-stream',
        buffer: Buffer.from('MZ'),
      },
    ]);

    await expect(page.getByRole('alert').filter({ hasText: /unsupported\.exe/i })).toBeVisible();
    await expect(page.getByText('valid-notes.md')).toBeVisible();
  });

  test('progresses through 5-state lifecycle: Received -> Source searchable -> Organizing -> Needs review', async ({
    page,
  }) => {
    test.setTimeout(30_000);
    await installBaseRoutes(page);
    await page.route('**/api/v1/conversations**', async (route) => {
      await route.fulfill({ json: { items: [] } });
    });
    await page.route('**/api/v1/memories**', async (route) => {
      await route.fulfill({ json: { items: [], total: 0 } });
    });

    const states = ['source_searchable', 'organizing', 'needs_review'] as const;
    let pollIdx = 0;

    await page.route('**/api/v1/ingest**', async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      if (url.pathname === '/api/v1/ingest' && req.method() === 'GET') {
        await route.fulfill({
          json: {
            items: [
              buildBaseDraft({
                ingest_id: 'ing_life_1',
                status: 'INDEXING',
                source_state: 'received',
                review_revision: 1,
                title: 'Lifecycle Doc',
              }),
            ],
          },
        });
        return;
      }

      if (url.pathname === '/api/v1/ingest/ing_life_1' && req.method() === 'GET') {
        const nextState = states[Math.min(pollIdx, states.length - 1)];
        pollIdx += 1;
        await route.fulfill({
          json: buildBaseDraft({
            ingest_id: 'ing_life_1',
            status: nextState === 'needs_review' ? 'AWAITING_REVIEW' : 'INDEXING',
            source_state: nextState,
            review_revision: 1 + pollIdx,
            title: 'Lifecycle Doc',
          }),
        });
        return;
      }

      await route.continue();
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    const badge = page.getByTestId('source-lifecycle-badge');
    await expect(badge).toHaveText('Received');
    await expect(badge).toHaveText('Source searchable', { timeout: 6000 });
    await expect(badge).toHaveText('Organizing', { timeout: 6000 });
    await expect(badge).toHaveText('Needs review', { timeout: 6000 });
  });

  test('renders persistent non-collapsible partial-extraction banner with exact unreadable page numbers', async ({
    page,
  }) => {
    await installBaseRoutes(page);
    await page.route('**/api/v1/conversations**', async (route) => {
      await route.fulfill({ json: { items: [] } });
    });
    await page.route('**/api/v1/memories**', async (route) => {
      await route.fulfill({ json: { items: [], total: 0 } });
    });
    await page.route('**/api/v1/ingest**', async (route) => {
      await route.fulfill({
        json: {
          items: [
            buildBaseDraft({
              ingest_id: 'ing_partial_1',
              status: 'INDEXED',
              source_state: 'source_searchable',
              sources: [
                {
                  source_id: 'src_partial_1',
                  source_kind: 'file',
                  original_filename: 'scanned-report.pdf',
                  byte_size: 4096,
                  page_count: 10,
                  char_count: 900,
                  extraction_status: 'PARTIAL',
                  unreadable_pages: [3, 7],
                  extraction_error_message: 'OCR timed out on pages 3 and 7 due to low contrast.',
                },
              ],
            }),
          ],
        },
      });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    const banner = page.getByTestId('partial-extraction-banner');
    await expect(banner).toBeVisible();
    await expect(banner).toContainText('Partially extracted');
    await expect(banner).toContainText('scanned-report.pdf');
    await expect(banner).toContainText('Unreadable pages: 3, 7');
    await expect(banner).toContainText('OCR timed out on pages 3 and 7 due to low contrast.');

    // Even after toggling the Parsing / Done steps closed, the partial banner stays visible
    const parsingTrigger = page.getByRole('button', { name: 'Parsing' });
    await parsingTrigger.click();
    await expect(banner).toBeVisible();
    await expect(banner).toContainText('Unreadable pages: 3, 7');
  });

  test('supports Uncertain Personal Facts triage (Confirm, Not about me, Edit, Reject) and editable suggested_tags PATCH', async ({
    page,
  }) => {
    await installBaseRoutes(page);
    await page.route('**/api/v1/conversations**', async (route) => {
      await route.fulfill({ json: { items: [] } });
    });
    await page.route('**/api/v1/memories**', async (route) => {
      await route.fulfill({ json: { items: [], total: 0 } });
    });

    const unitPayloads: Array<{ unitId: string; body: Record<string, unknown> }> = [];
    let patchBody: Record<string, unknown> | null = null;

    const draft = buildBaseDraft({
      suggested_tags: ['postgres', 'search'],
      units: [
        {
          id: 'u_confirm',
          unit_type: 'fact',
          subject_scope: 'user_possible',
          attributed_speaker: 'Alex',
          epistemic_status: 'uncertain',
          stated_source_date: '2026-12-18T00:00:00Z',
          exact_text: 'Fact one to confirm.',
          source_spans: [{ span_id: 's1', quotation: 'Fact one to confirm.', page_number: 1 }],
          publication_state: 'NEEDS_REVIEW',
        },
        {
          id: 'u_not_me',
          unit_type: 'fact',
          subject_scope: 'user_possible',
          attributed_speaker: 'Sam',
          epistemic_status: 'uncertain',
          exact_text: 'Fact two about someone else.',
          source_spans: [
            { span_id: 's2', quotation: 'Fact two about someone else.', page_number: 2 },
          ],
          publication_state: 'NEEDS_REVIEW',
        },
        {
          id: 'u_edit',
          unit_type: 'fact',
          subject_scope: 'user_possible',
          attributed_speaker: 'Alex',
          epistemic_status: 'uncertain',
          exact_text: 'Fact three needs edit.',
          source_spans: [{ span_id: 's3', quotation: 'Fact three needs edit.', page_number: 3 }],
          publication_state: 'NEEDS_REVIEW',
        },
        {
          id: 'u_reject',
          unit_type: 'fact',
          subject_scope: 'user_possible',
          attributed_speaker: 'Alex',
          epistemic_status: 'uncertain',
          exact_text: 'Fact four to reject.',
          source_spans: [{ span_id: 's4', quotation: 'Fact four to reject.', page_number: 4 }],
          publication_state: 'NEEDS_REVIEW',
        },
      ],
    });

    await page.route('**/api/v1/ingest**', async (route) => {
      const req = route.request();
      const url = new URL(req.url());

      if (url.pathname === '/api/v1/ingest' && req.method() === 'GET') {
        await route.fulfill({ json: { items: [draft] } });
        return;
      }

      if (url.pathname.includes('/units/') && url.pathname.endsWith('/decision')) {
        const unitId = url.pathname.split('/units/')[1].split('/decision')[0];
        const body = req.postDataJSON() as Record<string, unknown>;
        unitPayloads.push({ unitId, body });
        await route.fulfill({
          json: {
            unit_id: unitId,
            ingest_id: 'ing_v1053',
            action: body.action,
            publication_state: body.action === 'reject' ? 'REJECTED' : 'PUBLISHED',
            subject_scope: body.action === 'mark_not_personal' ? 'third_party' : 'user',
          },
        });
        return;
      }

      if (url.pathname === '/api/v1/ingest/ing_v1053' && req.method() === 'PATCH') {
        patchBody = req.postDataJSON() as Record<string, unknown>;
        await route.fulfill({
          json: {
            ...draft,
            tags: patchBody.tags,
            review_revision: 2,
          },
        });
        return;
      }

      await route.continue();
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    // 1. Uncertain Personal Facts triage
    const section = page.getByTestId('uncertain-personal-facts');
    await expect(section).toContainText('Uncertain personal facts (4)');

    await section.getByRole('button', { name: 'Confirm' }).first().click();
    await expect.poll(() => unitPayloads.length).toBe(1);

    await section.getByRole('button', { name: 'Not about me' }).first().click();
    await expect.poll(() => unitPayloads.length).toBe(2);

    await section.getByRole('button', { name: 'Edit' }).first().click();
    const editBox = page.getByLabel('Corrected fact');
    await editBox.fill('Fact three corrected in Chromium.');
    await section.getByRole('button', { name: 'Save correction' }).click();
    await expect.poll(() => unitPayloads.length).toBe(3);

    await section.getByRole('button', { name: 'Reject' }).click();
    await expect.poll(() => unitPayloads.length).toBe(4);
    await expect(section).toHaveCount(0);

    expect(unitPayloads).toEqual([
      { unitId: 'u_confirm', body: { action: 'confirm', review_revision: 1 } },
      { unitId: 'u_not_me', body: { action: 'mark_not_personal', review_revision: 1 } },
      {
        unitId: 'u_edit',
        body: {
          action: 'edit_correction',
          corrected_text: 'Fact three corrected in Chromium.',
          review_revision: 1,
        },
      },
      { unitId: 'u_reject', body: { action: 'reject', review_revision: 1 } },
    ]);

    // 2. Editable suggested_tags chip editor + PATCH
    await page.getByRole('button', { name: 'Remove tag search' }).click();
    const tagInput = page.getByRole('textbox', { name: 'Tags' });
    await tagInput.fill('rag');
    await tagInput.press('Enter');
    await page.getByRole('button', { name: 'Save edits' }).click();

    await expect.poll(() => patchBody).not.toBeNull();
    expect(patchBody).toEqual({
      review_revision: 1,
      title: 'Q1 Architecture Notes',
      summary: 'Notes covering retrieval and indexing.',
      tags: ['postgres', 'rag'],
    });
  });

  test('displays LibraryDrawer badges and submits inline submitMemoryCorrection payload', async ({
    page,
  }) => {
    await installBaseRoutes(page);
    await page.route('**/api/v1/conversations**', async (route) => {
      await route.fulfill({ json: { items: [] } });
    });
    await page.route('**/api/v1/ingest**', async (route) => {
      await route.fulfill({ json: { items: [] } });
    });

    const memory = {
      item_id: 'mem_v1053_lib',
      current_version_id: 'ver_v1053_lib',
      title: 'Quarterly Roadmap',
      summary: 'Draft roadmap notes.',
      source_kind: 'file',
      lifecycle_status: 'INDEXED',
      source_state: 'source_searchable',
      extraction_status: 'PARTIAL',
      partial: true,
      topics: ['roadmap'],
      tags: ['q1'],
      entities: [],
      version_number: 2,
      chunks_count: 5,
      created_at: '2026-12-10T00:00:00Z',
      updated_at: '2026-12-12T00:00:00Z',
    };

    let correctionPayload: Record<string, unknown> | null = null;

    await page.route('**/api/v1/memories**', async (route) => {
      const req = route.request();
      const url = new URL(req.url());

      if (
        url.pathname === '/api/v1/memories/mem_v1053_lib/corrections' &&
        req.method() === 'POST'
      ) {
        correctionPayload = req.postDataJSON() as Record<string, unknown>;
        await route.fulfill({
          status: 202,
          json: {
            ingest_id: 'ing_fix_1',
            job_id: 'job_fix_1',
            item_id: 'mem_v1053_lib',
            expected_version_id: 'ver_v1053_lib',
            source_revision_id: 'srev_fix_1',
            status: 'QUEUED',
            review_revision: 1,
            analysis_status: 'STALE',
          },
        });
        return;
      }

      if (url.pathname === '/api/v1/memories/mem_v1053_lib' && req.method() === 'GET') {
        await route.fulfill({
          json: {
            ...memory,
            claims: ['Launch target is February.'],
            extracted_text: 'Roadmap body text',
            sources: [],
          },
        });
        return;
      }

      await route.fulfill({ json: { items: [memory], total: 1 } });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto('/chat');

    // Library button was removed from Sidebar; open Knowledge Library via the app event.
    await expect(page.getByRole('button', { name: 'Library' })).toHaveCount(0);
    await page.evaluate(() => {
      window.dispatchEvent(new CustomEvent('wikime:open-memory', { detail: {} }));
    });
    const libraryDialog = page.getByRole('dialog', { name: 'Knowledge Library' });
    await expect(libraryDialog).toBeVisible();
    await expect(libraryDialog.getByText('Quarterly Roadmap')).toBeVisible();
    await expect(libraryDialog.getByText('Source searchable')).toBeVisible();
    await expect(libraryDialog.getByText('Partially extracted')).toBeVisible();

    await libraryDialog.getByText('Quarterly Roadmap').click();
    await expect(libraryDialog.getByText('Roadmap body text')).toBeVisible();

    await libraryDialog.getByRole('button', { name: 'Edit / Submit correction' }).click();
    await libraryDialog.getByLabel('Title').fill('Q1 Roadmap Revised');
    await libraryDialog.getByLabel('Summary').fill('Updated roadmap summary.');
    await libraryDialog.getByLabel('Tags (comma-separated)').fill('q1, launch');
    await libraryDialog.getByLabel('Correction').fill('Launch target moved to March.');
    await libraryDialog.getByRole('button', { name: 'Submit correction' }).click();

    await expect.poll(() => correctionPayload).not.toBeNull();
    expect(correctionPayload).toEqual({
      expected_version_id: 'ver_v1053_lib',
      title: 'Q1 Roadmap Revised',
      text: 'Launch target moved to March.\n\nSummary: Updated roadmap summary.\n\nTags: q1, launch',
    });
  });
});
