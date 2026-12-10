import React from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { toast } from 'sonner';
import { IngestReviewCard, IngestReviewTray } from '@/components/ingest/IngestReviewCard';
import type { IngestDraftDTO } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';
import { useIngestStore } from '@/stores/ingestStore';

vi.mock('sonner', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}));

function makeDraft(overrides: Partial<IngestDraftDTO> = {}): IngestDraftDTO {
  return {
    ingest_id: 'ing_100',
    status: 'AWAITING_REVIEW',
    review_revision: 1,
    title: 'PostgreSQL Indexing Guide',
    summary: 'Notes on HNSW and GIN indexes in PostgreSQL.',
    topics: ['postgres', 'indexing'],
    entities: ['PostgreSQL'],
    claims: ['GIN indexes accelerate tsvector full-text search.'],
    sources: [
      {
        source_id: 'src_1',
        source_kind: 'file',
        original_filename: 'pg-guide.pdf',
        byte_size: 4096,
        page_count: 4,
        char_count: 1420,
        extraction_status: 'COMPLETED',
      },
    ],
    extracted_text_preview: 'GIN indexes accelerate tsvector full-text search queries.',
    warnings: [],
    conflicts: [],
    failure: null,
    created_at: '2026-12-10T07:00:00Z',
    updated_at: '2026-12-10T07:01:00Z',
    ...overrides,
  };
}

function renderWithQuery(ui: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

function seedAuthenticated() {
  useAuthStore.getState().setSession({
    access_token: 'tok',
    token_type: 'bearer',
    expires_in: 900,
    user: { id: 'u1', email: 'u1@wikime.dev', display_name: 'User One' },
    workspace: { id: 'w1', org_id: 'o1', name: 'Personal', role: 'owner' },
  });
}

beforeEach(() => {
  useIngestStore.getState().resetIngests();
  seedAuthenticated();
  vi.stubGlobal('fetch', vi.fn());
  vi.clearAllMocks();
  Object.defineProperty(document, 'visibilityState', {
    configurable: true,
    value: 'visible',
  });
});

afterEach(() => {
  useIngestStore.getState().resetIngests();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('useIngest hydration & visibility-aware 2s polling', () => {
  it('hydrates active drafts on mount and polls every 2000ms only while visible, stopping at AWAITING_REVIEW', async () => {
    vi.useFakeTimers();

    const queuedDraft = makeDraft({ ingest_id: 'ing_poll', status: 'QUEUED', title: null });
    const analyzingDraft = makeDraft({
      ingest_id: 'ing_poll',
      status: 'ANALYZING',
      title: null,
    });
    const reviewDraft = makeDraft({
      ingest_id: 'ing_poll',
      status: 'AWAITING_REVIEW',
    });

    const fetchMock = vi
      .mocked(global.fetch)
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ items: [queuedDraft] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(analyzingDraft), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(reviewDraft), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );

    renderWithQuery(<IngestReviewTray />);

    // Flush mount hydration GET /api/v1/ingest?status=active
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock.mock.calls[0][0]).toBe('/api/v1/ingest?status=active');
    expect(screen.getByText(/upload received—processing/i)).toBeInTheDocument();

    // Advance 2000ms -> polls once and gets ANALYZING
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/ingest/ing_poll');

    // Hide tab -> no polling while hidden even after 10s
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);

    // Show tab -> resumes polling at 2000ms, gets AWAITING_REVIEW, and stops immediately
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(screen.getByDisplayValue('PostgreSQL Indexing Guide')).toBeInTheDocument();

    // No further polling once AWAITING_REVIEW
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it('applies exponential backoff on transient poll errors and shows Saved and searchable only on INDEXED', async () => {
    vi.useFakeTimers();

    const indexingDraft = makeDraft({ ingest_id: 'ing_idx', status: 'INDEXING' });
    const indexedDraft = makeDraft({ ingest_id: 'ing_idx', status: 'INDEXED' });

    const fetchMock = vi
      .mocked(global.fetch)
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ items: [indexingDraft] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(new Response('Server error', { status: 502 }))
      .mockResolvedValueOnce(
        new Response(JSON.stringify(indexedDraft), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );

    renderWithQuery(<IngestReviewTray />);

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.queryByText('Saved and searchable')).not.toBeInTheDocument();
    expect(toast.success).not.toHaveBeenCalledWith('Saved and searchable');

    // First poll at 2000ms fails with 502 -> next poll backs off to 4000ms
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);

    // At +2000ms (total 4000ms), backoff shouldn't have polled yet
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);

    // At +2000ms more (total 4000ms backoff elapsed), poll succeeds with INDEXED
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2000);
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(screen.getByText('Saved and searchable')).toBeInTheDocument();
    expect(toast.success).toHaveBeenCalledWith('Saved and searchable');
  });
});

describe('IngestReviewCard interactions', () => {
  it('renders source preview, non-blocking similarity score warning, and allows Save without blocking', async () => {
    const user = userEvent.setup();
    const draft = makeDraft({
      warnings: [
        {
          warning_id: 'warn_1',
          existing_item_id: 'item_old',
          existing_title: 'Postgres Index Tuning',
          similarity_score: 0.84,
          match_kind: 'RELATED_OVERLAP',
          reason: 'Related notes on GIN indexes.',
        },
      ],
    });

    const fetchMock = vi.mocked(global.fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ ...draft, status: 'INDEXING' }), {
        status: 202,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    renderWithQuery(<IngestReviewCard draft={draft} />);

    expect(screen.getByText('pg-guide.pdf')).toBeInTheDocument();
    expect(screen.getByText('4 pages · 1,420 chars')).toBeInTheDocument();
    expect(screen.getByText('0.84 similarity')).toBeInTheDocument();
    expect(screen.queryByText(/84% certain/i)).not.toBeInTheDocument();

    const titleInput = screen.getByLabelText('Title');
    await user.clear(titleInput);
    await user.type(titleInput, 'PostgreSQL Indexing Updated');

    const saveBtn = screen.getByRole('button', { name: 'Save to memory' });
    expect(saveBtn).toBeEnabled();
    await user.click(saveBtn);

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/v1/ingest/ing_100/confirm');
    expect(JSON.parse(init?.body as string)).toEqual({
      review_revision: 1,
      title: 'PostgreSQL Indexing Updated',
      summary: 'Notes on HNSW and GIN indexes in PostgreSQL.',
    });
  });

  it('requires conflict resolution with 4 actions, supports Merge returning to AWAITING_REVIEW before save, and refreshes on 409', async () => {
    const user = userEvent.setup();
    const draftWithConflict = makeDraft({
      conflicts: [
        {
          conflict_id: 'conf_1',
          existing_item_id: 'item_99',
          existing_title: 'Existing PG Guide',
          existing_claims: ['Use B-tree for equality checks.'],
          incoming_claims: ['Use GIN for full-text search.'],
          match_kind: 'CONTRADICTION',
          similarity_score: 0.93,
          requires_resolution: true,
          resolution_status: 'PENDING',
          reason: 'High overlap with existing guide.',
        },
      ],
    });

    const mergedDraft = makeDraft({
      review_revision: 2,
      title: 'Merged PostgreSQL Guide',
      summary: 'Combined B-tree and GIN index guidance.',
      conflicts: [
        {
          conflict_id: 'conf_1',
          existing_item_id: 'item_99',
          existing_title: 'Existing PG Guide',
          match_kind: 'CONTRADICTION',
          similarity_score: 0.93,
          requires_resolution: true,
          resolution_status: 'RESOLVED',
          resolution_action: 'MERGE',
        },
      ],
    });

    const staleLatestDraft = makeDraft({
      review_revision: 3,
      title: 'Server Newer Revision',
      summary: 'Updated in another tab.',
      conflicts: [],
    });

    const fetchMock = vi
      .mocked(global.fetch)
      // 1. Merge click -> POST /api/v1/conflicts/conf_1/resolve -> returns merged draft in AWAITING_REVIEW
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            conflict_id: 'conf_1',
            status: 'RESOLVED',
            ingest_id: 'ing_100',
            draft: mergedDraft,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        ),
      )
      // 2. Confirm click with rev 2 -> returns 409 with latest_draft (rev 3)
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            detail: { message: 'Stale revision', latest_draft: staleLatestDraft },
          }),
          { status: 409, headers: { 'Content-Type': 'application/json' } },
        ),
      )
      // 3. Confirm click again with rev 3 -> succeeds with INDEXED
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ...staleLatestDraft, status: 'INDEXED' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        }),
      );

    renderWithQuery(<IngestReviewCard draft={draftWithConflict} />);

    // Save button disabled until mandatory conflict is resolved
    expect(screen.getByRole('button', { name: 'Save to memory' })).toBeDisabled();
    expect(screen.getByText('Keep both')).toBeInTheDocument();
    expect(screen.getByText('Replace existing')).toBeInTheDocument();
    expect(screen.getByText('Merge')).toBeInTheDocument();
    expect(screen.getByText('Discard new')).toBeInTheDocument();
    expect(screen.getByText('Use B-tree for equality checks.')).toBeInTheDocument();
    expect(screen.getByText('Use GIN for full-text search.')).toBeInTheDocument();

    // Click Merge -> returns to AWAITING_REVIEW with merged title/summary before save
    await user.click(screen.getByRole('button', { name: 'Merge' }));
    await waitFor(() => {
      expect(screen.getByDisplayValue('Merged PostgreSQL Guide')).toBeInTheDocument();
    });
    expect(screen.getByText('rev 2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Save to memory' })).toBeEnabled();

    // Click Save -> 409 refreshes to rev 3
    await user.click(screen.getByRole('button', { name: 'Save to memory' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/loaded the latest version/i);
    expect(screen.getByDisplayValue('Server Newer Revision')).toBeInTheDocument();
    expect(screen.getByText('rev 3')).toBeInTheDocument();

    // Save again with rev 3 -> succeeds and shows Saved and searchable
    await user.click(screen.getByRole('button', { name: 'Save to memory' }));
    await waitFor(() => {
      expect(screen.getByText('Saved and searchable')).toBeInTheDocument();
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });

  it('sends selected conflict resolutions array on Save and supports Retry on failed drafts', async () => {
    const user = userEvent.setup();
    const conflictDraft = makeDraft({
      conflicts: [
        {
          conflict_id: 'conf_dup',
          existing_item_id: 'item_2',
          existing_title: 'Duplicate Doc',
          match_kind: 'EXACT_HASH_DUPLICATE',
          similarity_score: 1.0,
          requires_resolution: true,
          resolution_status: 'PENDING',
        },
      ],
    });

    const fetchMock = vi
      .mocked(global.fetch)
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ...conflictDraft, status: 'INDEXING' }), {
          status: 202,
          headers: { 'Content-Type': 'application/json' },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ ...conflictDraft, status: 'QUEUED', failure: null }), {
          status: 202,
          headers: { 'Content-Type': 'application/json' },
        }),
      );

    renderWithQuery(<IngestReviewCard draft={conflictDraft} />);
    await user.click(screen.getByRole('button', { name: 'Keep both' }));
    await user.click(screen.getByRole('button', { name: 'Save to memory' }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
    expect(JSON.parse(fetchMock.mock.calls[0][1]?.body as string)).toEqual({
      review_revision: 1,
      title: 'PostgreSQL Indexing Guide',
      summary: 'Notes on HNSW and GIN indexes in PostgreSQL.',
      resolutions: [{ conflict_id: 'conf_dup', action: 'KEEP_BOTH' }],
    });

    // Render failed retryable draft
    useIngestStore.getState().resetIngests();
    const failedDraft = makeDraft({
      ingest_id: 'ing_fail',
      status: 'FAILED',
      failure: {
        stage: 'EXTRACTING',
        code: 'TIMEOUT',
        message: 'Extractor timed out',
        retryable: true,
      },
    });
    renderWithQuery(<IngestReviewCard draft={failedDraft} />);
    expect(screen.getByText('Extractor timed out')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledTimes(2);
    });
    expect(fetchMock.mock.calls[1][0]).toBe('/api/v1/ingest/ing_fail/retry');
  });
});
