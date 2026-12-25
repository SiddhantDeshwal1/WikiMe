import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useIngest } from '@/hooks/useIngest';
import { submitIngest } from '@/lib/apiClient';
import { useAuthStore } from '@/stores/authStore';
import { useIngestStore } from '@/stores/ingestStore';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ replace: vi.fn(), push: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => '/chat',
}));

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

beforeEach(() => {
  useIngestStore.getState().resetIngests();
  useAuthStore.getState().setSession({
    access_token: 'batch-test-token',
    token_type: 'bearer',
    expires_in: 900,
    user: { id: 'u1', email: 'u1@wikime.dev', display_name: 'User One' },
    workspace: { id: 'w1', org_id: 'o1', name: 'Personal', role: 'owner' },
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('batch ingestion contract', () => {
  it('submits each source independently and stores every returned draft and rejection', async () => {
    const response = {
      batch_id: 'batch-1',
      rejected_files: [{ filename: 'bad.exe', code: 'UNSUPPORTED', message: 'Unsupported file.' }],
      items: [
        {
          ingest_id: 'draft-text',
          job_id: 'job-text',
          status: 'QUEUED',
          review_revision: 1,
          message: 'Received',
          source_kind: 'pasted_text',
          source_filename: null,
        },
        {
          ingest_id: 'draft-file',
          job_id: 'job-file',
          status: 'QUEUED',
          review_revision: 1,
          message: 'Received',
          source_kind: 'file',
          source_filename: 'good.txt',
          source_byte_size: 4,
        },
      ],
    };
    const fetchMock = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify(response), { status: 202 }),
    );
    vi.stubGlobal('fetch', fetchMock);
    const { result } = renderHook(() => useIngest({ autoHydrate: false }));
    const files = [new File(['good'], 'good.txt'), new File(['bad'], 'bad.exe')];

    await act(async () => {
      await result.current.submitIngest({ text: 'My note', files });
    });

    const body = fetchMock.mock.calls[0][1]?.body as FormData;
    expect(body.get('multi_source_batch')).toBe('true');
    expect(body.get('allow_partial')).toBe('true');
    expect(new Headers(fetchMock.mock.calls[0][1]?.headers).get('Idempotency-Key')).toBeTruthy();
    const state = useIngestStore.getState();
    expect(state.orderedIds).toHaveLength(2);
    expect(state.orderedIds).toContain('draft-text');
    expect(state.orderedIds).toContain('draft-file');
    expect(state.drafts['draft-file'].sources[0].original_filename).toBe('good.txt');
    expect(state.drafts['draft-text'].extracted_text_preview).toBe('My note');
    expect(state.batchId).toBe('batch-1');
    expect(state.rejectedFiles).toHaveLength(1);
  });

  it('sends the batch flag for JSON text and wraps a legacy single response', async () => {
    const legacy = {
      ingest_id: 'legacy-draft',
      job_id: 'legacy-job',
      status: 'QUEUED',
      review_revision: 1,
      message: 'Received',
    };
    const fetchMock = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify(legacy), { status: 202 }),
    );
    vi.stubGlobal('fetch', fetchMock);

    const result = await submitIngest({ text: 'A note', asJson: true });

    expect(JSON.parse(fetchMock.mock.calls[0][1]?.body as string).multi_source_batch).toBe(true);
    expect(result.items).toEqual([legacy]);
  });
});
