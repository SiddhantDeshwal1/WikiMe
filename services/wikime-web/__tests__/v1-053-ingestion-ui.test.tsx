import React from 'react';
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IngestReviewCard, IngestReviewTray } from '@/components/ingest/IngestReviewCard';
import { ConflictResolutionDrawer } from '@/components/conflict/ConflictResolutionDrawer';
import { LibraryDrawer } from '@/components/panels/LibraryDrawer';
import { registerQueryClient } from '@/lib/apiClient';
import { validateIngestFiles, validateIngestFilesPartial } from '@/lib/commands';
import {
  extractUnreadablePages,
  formatSourceExtractionStatus,
  getIngestDisplay,
  getSourceLifecycleDisplay,
} from '@/lib/ingestDisplay';
import type {
  ConflictRecordDTO,
  IngestDraftDTO,
  KnowledgeUnitDTO,
  SourceLifecycleState,
} from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';
import { useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => '/chat',
}));

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}));

function makeFile(name: string, size: number, type = 'text/plain'): File {
  const file = new File(['x'], name, { type });
  Object.defineProperty(file, 'size', { value: size, configurable: true });
  return file;
}

function makeDraft(overrides: Partial<IngestDraftDTO> = {}): IngestDraftDTO {
  return {
    ingest_id: 'ing_v53',
    status: 'AWAITING_REVIEW',
    review_revision: 1,
    title: 'Architecture Spec',
    summary: 'Initial summary of the architecture spec.',
    topics: ['architecture'],
    entities: ['WikiMe'],
    claims: ['Source text is searchable before enrichment finishes.'],
    sources: [
      {
        source_id: 'src_1',
        source_kind: 'file',
        original_filename: 'spec.pdf',
        byte_size: 4096,
        page_count: 6,
        char_count: 2400,
        extraction_status: 'COMPLETED',
      },
    ],
    extracted_text_preview: 'Source text preview.',
    warnings: [],
    conflicts: [],
    failure: null,
    created_at: '2026-12-20T09:00:00Z',
    updated_at: '2026-12-20T09:01:00Z',
    ...overrides,
  };
}

function makeUnit(overrides: Partial<KnowledgeUnitDTO> = {}): KnowledgeUnitDTO {
  return {
    id: 'unit_1',
    unit_type: 'fact',
    subject_scope: 'user_possible',
    attributed_speaker: 'Alex',
    epistemic_status: 'uncertain',
    stated_source_date: '2026-12-18T00:00:00Z',
    event_at: '2026-12-22T00:00:00Z',
    exact_text: 'Alex prefers morning standups at 9am.',
    source_spans: [
      {
        span_id: 'sp_1',
        quotation: 'I think Alex prefers morning standups at 9am.',
        page_number: 2,
      },
    ],
    publication_state: 'NEEDS_REVIEW',
    ...overrides,
  };
}

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  registerQueryClient(client);
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { client, wrapper };
}

function seedAuthenticated() {
  useAuthStore.getState().setSession({
    access_token: 'tok_v53',
    token_type: 'bearer',
    expires_in: 900,
    user: { id: 'u1', email: 'u1@wikime.dev', display_name: 'User One' },
    workspace: { id: 'w1', org_id: 'o1', name: 'Personal', role: 'owner' },
  });
}

beforeEach(() => {
  useIngestStore.getState().resetIngests();
  useUIStore.setState({ isLibraryDrawerOpen: false });
  seedAuthenticated();
  vi.stubGlobal('fetch', vi.fn());
  vi.clearAllMocks();
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    value: 'visible',
  });
});

afterEach(() => {
  registerQueryClient(null);
  useIngestStore.getState().resetIngests();
  useUIStore.setState({ isLibraryDrawerOpen: false });
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('V1_053 partial batch file validation', () => {
  it('accepts valid files while rejecting unsupported, oversized, and overflow files with codes', () => {
    const valid1 = makeFile('notes.md', 1024, 'text/markdown');
    const badExt = makeFile('archive.exe', 1024, 'application/octet-stream');
    const tooLarge = makeFile('huge.pdf', 11 * 1024 * 1024, 'application/pdf');
    const valid2 = makeFile('a.txt', 9 * 1024 * 1024);
    const valid3 = makeFile('b.txt', 9 * 1024 * 1024);
    const valid4 = makeFile('c.txt', 6 * 1024 * 1024);
    const overflowTotal = makeFile('e.txt', 2 * 1024 * 1024);

    const partial = validateIngestFilesPartial([
      valid1,
      badExt,
      tooLarge,
      valid2,
      valid3,
      valid4,
      overflowTotal,
    ]);

    expect(partial.accepted.map((f) => f.name)).toEqual(['notes.md', 'a.txt', 'b.txt', 'c.txt']);
    expect(partial.rejected).toHaveLength(3);
    expect(partial.rejected.map((r) => [r.file.name, r.code])).toEqual([
      ['archive.exe', 'UNSUPPORTED_TYPE'],
      ['huge.pdf', 'FILE_TOO_LARGE'],
      ['e.txt', 'TOTAL_SIZE_EXCEEDED'],
    ]);

    const countExisting = [
      makeFile('1.txt', 100),
      makeFile('2.txt', 100),
      makeFile('3.txt', 100),
      makeFile('4.txt', 100),
      makeFile('5.txt', 100),
    ];
    const countOverflow = validateIngestFilesPartial([makeFile('6.txt', 100)], countExisting);
    expect(countOverflow.accepted).toHaveLength(5);
    expect(countOverflow.rejected).toHaveLength(1);
    expect(countOverflow.rejected[0].code).toBe('MAX_FILES_EXCEEDED');

    // Backward compatibility: validateIngestFiles still rejects the entire batch on error
    const legacy = validateIngestFiles([valid1, badExt]);
    expect(legacy.accepted).toEqual([]);
    expect(legacy.error).toMatch(/Unsupported file/i);
  });
});

describe('V1_053 5-state lifecycle badge projection & partial extraction helpers', () => {
  it.each<[SourceLifecycleState, string]>([
    ['received', 'Received'],
    ['source_searchable', 'Source searchable'],
    ['organizing', 'Organizing'],
    ['needs_review', 'Needs review'],
    ['failed', 'Failed'],
  ])('projects source_state "%s" to badge label "%s"', (state, expectedLabel) => {
    const info = getSourceLifecycleDisplay(state);
    expect(info.label).toBe(expectedLabel);

    const projected = getIngestDisplay({
      status: 'INDEXING',
      source_state: state,
      enrichment_status: null,
      failure: null,
    });
    expect(projected.displayStage).toBe(expectedLabel);
    expect(projected.sourceState).toBe(state);
  });

  it('formats PARTIAL extraction status and extracts unreadable page numbers', () => {
    expect(formatSourceExtractionStatus('PARTIAL')).toBe('Partially extracted');
    expect(
      extractUnreadablePages({
        unreadable_pages: [5, 2],
        extraction_error_message: 'OCR failed on pages 3-4 and 7',
      }),
    ).toEqual([2, 3, 4, 5, 7]);
  });
});

describe('V1_053 concurrent bounded polling & immediate source_searchable cache invalidation', () => {
  it('invalidates memories and search caches immediately when a draft reaches source_searchable and guards stale polls on reset', async () => {
    vi.useFakeTimers();
    const { client, wrapper } = createWrapper();
    const invalidateSpy = vi.spyOn(client, 'invalidateQueries');

    const draftA = makeDraft({
      ingest_id: 'ing_a',
      status: 'INDEXING',
      source_state: 'received',
    });
    const draftB = makeDraft({
      ingest_id: 'ing_b',
      status: 'INDEXING',
      source_state: 'received',
    });

    const searchableA = makeDraft({
      ingest_id: 'ing_a',
      status: 'INDEXING',
      source_state: 'source_searchable',
    });

    let resolveB!: (value: Response) => void;
    const pendingB = new Promise<Response>((resolve) => {
      resolveB = resolve;
    });

    const fetchMock = vi.mocked(global.fetch).mockImplementation((input) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/v1/ingest?status=active') {
        return Promise.resolve(
          new Response(JSON.stringify({ items: [draftA, draftB] }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      if (url === '/api/v1/ingest/ing_a') {
        return Promise.resolve(
          new Response(JSON.stringify(searchableA), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          }),
        );
      }
      if (url === '/api/v1/ingest/ing_b') {
        return pendingB;
      }
      return Promise.resolve(new Response('{}', { status: 404 }));
    });

    render(<IngestReviewTray />, { wrapper });

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // Advance 2s -> BOTH ing_a and ing_b are polled concurrently (not blocked on ing_b)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);

    // Resolve ing_b after ing_a already completed
    await act(async () => {
      resolveB(
        new Response(JSON.stringify(draftB), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(useIngestStore.getState().drafts.ing_a?.source_state).toBe('source_searchable');
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['memories'] });
    expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['search'] });

    // Stale-poll generation guard: reset store while a poll is in flight
    let resolveStale!: (value: Response) => void;
    fetchMock.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          resolveStale = resolve;
        }),
    );

    useIngestStore.getState().upsertDraft(
      makeDraft({
        ingest_id: 'ing_stale_poll',
        status: 'INDEXING',
        source_state: 'organizing',
      }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });

    useIngestStore.getState().resetIngests();

    await act(async () => {
      resolveStale(
        new Response(
          JSON.stringify(
            makeDraft({ ingest_id: 'ing_stale_poll', source_state: 'source_searchable' }),
          ),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      );
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(useIngestStore.getState().drafts.ing_stale_poll).toBeUndefined();
  });
});

describe('V1_053 IngestReviewCard features', () => {
  it('shows persistent partial-extraction banner with exact unreadable page numbers and error message even when steps are collapsed', () => {
    const draft = makeDraft({
      source_state: 'source_searchable',
      status: 'INDEXED',
      sources: [
        {
          source_id: 'src_partial',
          source_kind: 'file',
          original_filename: 'scanned-report.pdf',
          byte_size: 2048,
          page_count: 10,
          char_count: 900,
          extraction_status: 'PARTIAL',
          unreadable_pages: [3, 7],
          extraction_error_message: 'OCR timed out on pages 3 and 7 due to low contrast.',
        },
      ],
    });

    const { wrapper } = createWrapper();
    render(<IngestReviewCard draft={draft} />, { wrapper });

    expect(screen.getByTestId('source-lifecycle-badge')).toHaveTextContent('Source searchable');
    const banner = screen.getByTestId('partial-extraction-banner');
    expect(banner).toBeVisible();
    expect(banner).toHaveTextContent('Partially extracted');
    expect(banner).toHaveTextContent('scanned-report.pdf');
    expect(banner).toHaveTextContent('Unreadable pages: 3, 7');
    expect(banner).toHaveTextContent('OCR timed out on pages 3 and 7 due to low contrast.');
  });

  it('supports Uncertain Personal Facts triage actions: Confirm, Not about me, Edit, and Reject', async () => {
    const user = userEvent.setup();
    const u1 = makeUnit({ id: 'u_confirm', exact_text: 'Fact one to confirm.' });
    const u2 = makeUnit({ id: 'u_not_me', exact_text: 'Fact two about someone else.' });
    const u3 = makeUnit({ id: 'u_edit', exact_text: 'Fact three needs edit.' });
    const u4 = makeUnit({ id: 'u_reject', exact_text: 'Fact four to reject.' });

    const draft = makeDraft({
      source_state: 'needs_review',
      units: [u1, u2, u3, u4],
    });

    const fetchMock = vi.mocked(global.fetch).mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      const body = init?.body ? JSON.parse(init.body as string) : {};
      const unitId = url.split('/units/')[1]?.split('/decision')[0];
      return new Response(
        JSON.stringify({
          unit_id: unitId,
          ingest_id: 'ing_v53',
          action: body.action,
          publication_state: body.action === 'reject' ? 'REJECTED' : 'PUBLISHED',
          subject_scope: body.action === 'mark_not_personal' ? 'third_party' : 'user',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    });

    const { wrapper } = createWrapper();
    render(<IngestReviewCard draft={draft} />, { wrapper });

    const section = screen.getByTestId('uncertain-personal-facts');
    expect(section).toHaveTextContent('Uncertain personal facts (4)');
    expect(section).toHaveTextContent('Alex');
    expect(section).toHaveTextContent('Uncertain');
    expect(section).toHaveTextContent('Dec 18, 2026');
    expect(section).toHaveTextContent('Dec 22, 2026');

    // Confirm u1
    await user.click(within(section).getAllByRole('button', { name: 'Confirm' })[0]);
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/ingest/ing_v53/units/u_confirm/decision',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ action: 'confirm', review_revision: 1 }),
        }),
      );
    });

    // Not about me u2
    await user.click(within(section).getAllByRole('button', { name: 'Not about me' })[0]);
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/ingest/ing_v53/units/u_not_me/decision',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ action: 'mark_not_personal', review_revision: 1 }),
        }),
      );
    });

    // Edit u3
    await user.click(within(section).getAllByRole('button', { name: 'Edit' })[0]);
    const editArea = screen.getByLabelText('Corrected fact');
    await user.clear(editArea);
    await user.type(editArea, 'Alex prefers afternoon standups at 2pm.');
    await user.click(screen.getByRole('button', { name: 'Save correction' }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/ingest/ing_v53/units/u_edit/decision',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({
            action: 'edit_correction',
            corrected_text: 'Alex prefers afternoon standups at 2pm.',
            review_revision: 1,
          }),
        }),
      );
    });

    // Reject u4
    await user.click(within(section).getByRole('button', { name: 'Reject' }));
    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/ingest/ing_v53/units/u_reject/decision',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ action: 'reject', review_revision: 1 }),
        }),
      );
    });

    await waitFor(() => {
      expect(screen.queryByTestId('uncertain-personal-facts')).not.toBeInTheDocument();
    });
  });

  it('edits suggested_tags chips and saves them via PATCH /api/v1/ingest/:id', async () => {
    const user = userEvent.setup();
    const draft = makeDraft({
      suggested_tags: ['postgres', 'search'],
    });

    const fetchMock = vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ ...draft, tags: ['postgres', 'rag'], review_revision: 2 }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    const { wrapper } = createWrapper();
    render(<IngestReviewCard draft={draft} />, { wrapper });

    expect(screen.getByText('postgres')).toBeInTheDocument();
    expect(screen.getByText('search')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Remove tag search' }));
    const tagInput = screen.getByLabelText('Tags');
    await user.type(tagInput, 'rag{Enter}');
    await user.click(screen.getByRole('button', { name: 'Save edits' }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
    expect(fetchMock.mock.calls[0][0]).toBe('/api/v1/ingest/ing_v53');
    expect(fetchMock.mock.calls[0][1]?.method).toBe('PATCH');
    expect(JSON.parse(fetchMock.mock.calls[0][1]?.body as string)).toEqual({
      review_revision: 1,
      title: 'Architecture Spec',
      summary: 'Initial summary of the architecture spec.',
      tags: ['postgres', 'rag'],
    });
  });

  it('renders side-by-side conflict excerpts, filenames, dates, and claim_pairs', () => {
    const draft = makeDraft({
      conflicts: [
        {
          conflict_id: 'conf_v53',
          existing_item_id: 'item_1',
          existing_title: 'Deployment Runbook',
          existing_filename: 'old-runbook.md',
          existing_date: '2026-11-01T00:00:00Z',
          existing_excerpt: 'Deploy window is Fridays at 18:00 UTC.',
          incoming_filename: 'new-runbook.md',
          incoming_date: '2026-12-20T00:00:00Z',
          incoming_excerpt: 'Deploy window is Tuesdays at 10:00 UTC.',
          claim_pairs: [
            {
              existing_claim: 'Deploys run on Fridays.',
              incoming_claim: 'Deploys run on Tuesdays.',
              relationship: 'CONTRADICTS',
              explanation: 'Different release schedule.',
            },
          ],
          match_kind: 'CONTRADICTION',
          similarity_score: 0.94,
          requires_resolution: true,
          resolution_status: 'PENDING',
        },
      ],
    });

    const { wrapper } = createWrapper();
    render(<IngestReviewCard draft={draft} />, { wrapper });

    expect(screen.getByText(/old-runbook\.md/)).toBeInTheDocument();
    expect(screen.getByText(/new-runbook\.md/)).toBeInTheDocument();
    expect(screen.getByText('Deploy window is Fridays at 18:00 UTC.')).toBeInTheDocument();
    expect(screen.getByText('Deploy window is Tuesdays at 10:00 UTC.')).toBeInTheDocument();
    expect(screen.getByText('Deploys run on Fridays.')).toBeInTheDocument();
    expect(screen.getByText('Deploys run on Tuesdays.')).toBeInTheDocument();
    expect(screen.getByText('CONTRADICTS')).toBeInTheDocument();
    expect(screen.getByText('Different release schedule.')).toBeInTheDocument();
  });
});

describe('V1_053 ConflictResolutionDrawer & LibraryDrawer updates', () => {
  it('ConflictResolutionDrawer displays target_scope and side-by-side diff excerpts', () => {
    const conflicts: ConflictRecordDTO[] = [
      {
        conflict_id: 'cnf_scope',
        ingest_id: 'ing_1',
        existing_item_id: 'mem_1',
        existing_title: 'Security Policy',
        existing_filename: 'policy-v1.pdf',
        existing_excerpt: 'Token TTL is 15 minutes.',
        incoming_filename: 'policy-v2.pdf',
        incoming_excerpt: 'Token TTL is 60 minutes.',
        target_scope: 'assertion',
        match_kind: 'CONTRADICTION',
        similarity_score: 0.92,
        requires_resolution: true,
        resolution_status: 'PENDING',
        reason: 'Token expiry mismatch.',
      },
    ];

    const { wrapper } = createWrapper();
    render(<ConflictResolutionDrawer conflicts={conflicts} />, { wrapper });

    expect(screen.getByTestId('conflict-target-scope')).toHaveTextContent('Scope: assertion');
    expect(screen.getByText('policy-v1.pdf')).toBeInTheDocument();
    expect(screen.getByText('policy-v2.pdf')).toBeInTheDocument();
    expect(screen.getByText('Token TTL is 15 minutes.')).toBeInTheDocument();
    expect(screen.getByText('Token TTL is 60 minutes.')).toBeInTheDocument();
  });

  it('LibraryDrawer displays lifecycle/partial badges and submits inline corrections via submitMemoryCorrection', async () => {
    const user = userEvent.setup();
    const { wrapper } = createWrapper();
    useUIStore.setState({ isLibraryDrawerOpen: true });

    const memory = {
      item_id: 'mem_v53',
      current_version_id: 'ver_v53',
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

    const fetchMock = vi.mocked(global.fetch).mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/v1/memories/mem_v53/corrections' && init?.method === 'POST') {
        return new Response(
          JSON.stringify({
            ingest_id: 'ing_fix',
            job_id: 'job_fix',
            item_id: 'mem_v53',
            expected_version_id: 'ver_v53',
            source_revision_id: 'srev_fix',
            status: 'QUEUED',
            review_revision: 1,
            analysis_status: 'STALE',
          }),
          { status: 202, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.startsWith('/api/v1/memories/mem_v53')) {
        return new Response(
          JSON.stringify({
            ...memory,
            claims: ['Launch target is February.'],
            extracted_text: 'Roadmap body text',
            sources: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.startsWith('/api/v1/memories')) {
        return new Response(JSON.stringify({ items: [memory], total: 1 }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('{}', { status: 404 });
    });

    render(<LibraryDrawer />, { wrapper });

    expect(await screen.findByText('Quarterly Roadmap')).toBeInTheDocument();
    expect(screen.getByText('Source searchable')).toBeInTheDocument();
    expect(screen.getByText('Partially extracted')).toBeInTheDocument();

    await user.click(screen.getByText('Quarterly Roadmap'));
    expect(await screen.findByText('Roadmap body text')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Edit / Submit correction' }));

    const titleField = screen.getByLabelText('Title');
    await user.clear(titleField);
    await user.type(titleField, 'Q1 Roadmap Revised');

    const summaryField = screen.getByLabelText('Summary');
    await user.clear(summaryField);
    await user.type(summaryField, 'Updated roadmap summary.');

    const tagsField = screen.getByLabelText('Tags (comma-separated)');
    await user.clear(tagsField);
    await user.type(tagsField, 'q1, launch');

    await user.type(screen.getByLabelText('Correction'), 'Launch target moved to March.');
    await user.click(screen.getByRole('button', { name: 'Submit correction' }));

    await waitFor(() => {
      const correctionCall = fetchMock.mock.calls.find(
        ([url, init]) => url === '/api/v1/memories/mem_v53/corrections' && init?.method === 'POST',
      );
      expect(correctionCall).toBeDefined();
      const body = JSON.parse(correctionCall![1]?.body as string);
      expect(body.expected_version_id).toBe('ver_v53');
      expect(body.title).toBe('Q1 Roadmap Revised');
      expect(body.text).toContain('Launch target moved to March.');
      expect(body.text).toContain('Summary: Updated roadmap summary.');
      expect(body.text).toContain('Tags: q1, launch');
    });
  });
});
