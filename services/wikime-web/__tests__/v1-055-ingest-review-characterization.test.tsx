import React from 'react';
import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import IngestReviewCardDefault, {
  IngestReviewCard,
  IngestReviewTray,
} from '@/components/ingest/IngestReviewCard';
import type { IngestDraftDTO } from '@/lib/dtos';
import { useIngestStore } from '@/stores/ingestStore';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), prefetch: vi.fn() }),
  usePathname: () => '/chat',
}));

describe('V1_055 IngestReviewCard exports & accessibility characterization', () => {
  beforeEach(() => {
    useIngestStore.setState({ drafts: {} });
  });

  it('exports default, named IngestReviewCard, and IngestReviewTray identically', () => {
    expect(IngestReviewCardDefault).toBe(IngestReviewCard);
    expect(typeof IngestReviewTray).toBe('function');
  });

  it('renders lifecycle badge, persistent partial extraction banner outside ThoughtChain, and scoped labels', () => {
    const draft: IngestDraftDTO = {
      ingest_id: 'ing-char-1',
      status: 'AWAITING_REVIEW',
      source_state: 'needs_review',
      review_revision: 1,
      title: 'Atlas Runbook',
      summary: 'Summary of Atlas.',
      topics: [],
      entities: [],
      claims: [],
      extracted_text_preview: null,
      failure: null,
      suggested_tags: ['atlas', 'postgres'],
      created_at: '2026-12-27T12:00:00Z',
      updated_at: '2026-12-27T12:01:00Z',
      sources: [
        {
          source_id: 'src-1',
          source_kind: 'file',
          original_filename: 'atlas.pdf',
          declared_mime: 'application/pdf',
          extraction_status: 'partial',
          byte_size: 1024,
          page_count: 10,
          char_count: 420,
          unreadable_pages: [3, 7],
        },
      ],
      warnings: [],
      conflicts: [],
    };

    render(<IngestReviewCard draft={draft} />);
    expect(screen.getByTestId('source-lifecycle-badge')).toBeInTheDocument();
    const banner = screen.getByTestId('partial-extraction-banner');
    expect(banner).toHaveAttribute('role', 'alert');
    expect(banner).toHaveAttribute('aria-label', 'Partial extraction warning');
    expect(screen.getByLabelText('Upload progress')).toBeInTheDocument();
    expect(screen.getByLabelText('Upload progress').contains(banner)).toBe(false);
    expect(document.getElementById('ingest-title-ing-char-1')).toBeInTheDocument();
    expect(document.getElementById('ingest-summary-ing-char-1')).toBeInTheDocument();
    expect(document.getElementById('ingest-tags-ing-char-1')).toBeInTheDocument();
  });
});
