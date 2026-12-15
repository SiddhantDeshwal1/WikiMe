'use client';

import React, { useMemo, useState } from 'react';
import { useRouter } from 'next/navigation';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertCircle, CheckCircle2, Loader2, RefreshCw, Search, Trash2 } from 'lucide-react';
import { toast } from 'sonner';
import { listDeadReports, listIngests } from '@/lib/apiClient';
import { getIngestDisplay } from '@/lib/ingestDisplay';
import type { DeadReportDTO } from '@/lib/dtos';
import { useIngest } from '@/hooks/useIngest';
import { useAuthStore } from '@/stores/authStore';
import { cn } from '@/lib/utils';
import { ManualPasteModal } from './ManualPasteModal';
import { TriageItemRow } from './TriageItemRow';

const FILTER_LABELS: Record<'ALL' | '403' | '429' | '404', string> = {
  ALL: 'All',
  '403': '403',
  '429': '429',
  '404': '404',
};

export function TriageDashboard() {
  const router = useRouter();
  const queryClient = useQueryClient();
  const workspaceId = useAuthStore((s) => s.workspaceId);
  const { retryDraft, discardDraft, setActiveDraftId } = useIngest({ autoHydrate: false });

  const [selectedItem, setSelectedItem] = useState<DeadReportDTO | null>(null);
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedFilter, setSelectedFilter] = useState<'ALL' | '403' | '429' | '404'>('ALL');
  const [busyDraftId, setBusyDraftId] = useState<string | null>(null);

  const deadReportsQuery = useQuery({
    queryKey: ['dead-reports', workspaceId],
    queryFn: ({ signal }) => listDeadReports(signal),
  });

  const failedDraftsQuery = useQuery({
    queryKey: ['ingests', 'failed', workspaceId],
    queryFn: ({ signal }) => listIngests('failed', signal),
  });

  const items = useMemo(() => deadReportsQuery.data ?? [], [deadReportsQuery.data]);
  const failedDrafts = useMemo(
    () => (failedDraftsQuery.data ?? []).filter((d) => d.status === 'FAILED'),
    [failedDraftsQuery.data],
  );

  const handleOpenResolve = (item: DeadReportDTO) => {
    setSelectedItem(item);
    setIsModalOpen(true);
  };

  const handleResolveSuccess = () => {
    void queryClient.invalidateQueries({ queryKey: ['dead-reports'] });
  };

  const handleRetryFailedDraft = async (ingestId: string) => {
    if (busyDraftId) return;
    setBusyDraftId(ingestId);
    try {
      await retryDraft(ingestId);
      setActiveDraftId(ingestId);
      void queryClient.invalidateQueries({ queryKey: ['ingests', 'failed'] });
      router.push('/chat');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to retry upload.');
    } finally {
      setBusyDraftId(null);
    }
  };

  const handleDiscardFailedDraft = async (ingestId: string, reviewRevision: number) => {
    if (busyDraftId) return;
    setBusyDraftId(ingestId);
    try {
      await discardDraft(ingestId, reviewRevision);
      void queryClient.invalidateQueries({ queryKey: ['ingests', 'failed'] });
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to discard failed upload.');
    } finally {
      setBusyDraftId(null);
    }
  };

  const filteredItems = items.filter((item) => {
    const q = searchQuery.toLowerCase();
    const matchesSearch =
      item.source_url.toLowerCase().includes(q) ||
      item.error_code.toLowerCase().includes(q) ||
      item.error_message.toLowerCase().includes(q);

    if (!matchesSearch) return false;

    if (selectedFilter === '403') return item.error_code.includes('403');
    if (selectedFilter === '429') return item.error_code.includes('429');
    if (selectedFilter === '404') return item.error_code.includes('404');
    return true;
  });

  const count403 = items.filter((i) => i.error_code.includes('403')).length;
  const count429 = items.filter((i) => i.error_code.includes('429')).length;
  const count404 = items.filter((i) => i.error_code.includes('404')).length;

  return (
    <div className="min-h-full bg-[var(--bg-page)] text-[var(--text-primary)] pt-6 md:pt-12 pb-12 px-4 sm:px-8 max-w-7xl mx-auto">
      {/* Header Section */}
      <div className="pb-6 border-b border-[var(--border-hairline)]">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-[28px] leading-[1.15] font-medium tracking-[-0.02em] text-[var(--text-primary)]">
              Dead-Letter Scraping Triage
            </h1>
            <p className="mt-2 text-sm text-[var(--text-secondary)]">
              Recover failed scrapes by pasting source text directly or retrying failed uploads
            </p>
          </div>
        </div>

        {/* Summary Strip */}
        <div className="mt-6 bg-[var(--bg-card)] border border-[var(--border-hairline)] rounded-xl flex flex-col sm:flex-row sm:items-stretch divide-y sm:divide-y-0 sm:divide-x divide-[var(--border-hairline)]">
          <div className="px-5 py-3 sm:min-w-[200px] flex items-baseline justify-between sm:block">
            <span className="text-xs text-[var(--text-secondary)]">Pending items</span>
            <div className="text-2xl font-medium text-[var(--text-primary)] tabular-nums sm:mt-1">
              {items.length}
            </div>
          </div>
          <div className="flex-1 grid grid-cols-1 sm:grid-cols-3 divide-y sm:divide-y-0 sm:divide-x divide-[var(--border-hairline)]">
            <div className="px-5 py-3 flex items-baseline justify-between sm:block">
              <span className="text-xs text-[var(--text-muted)]">Bot blocks (403)</span>
              <div
                className={cn(
                  'text-lg font-medium tabular-nums sm:mt-1',
                  count403 > 0 ? 'text-[var(--text-secondary)]' : 'text-[var(--text-muted)]',
                )}
              >
                {count403}
              </div>
            </div>
            <div className="px-5 py-3 flex items-baseline justify-between sm:block">
              <span className="text-xs text-[var(--text-muted)]">Rate limits (429)</span>
              <div
                className={cn(
                  'text-lg font-medium tabular-nums sm:mt-1',
                  count429 > 0 ? 'text-[var(--text-secondary)]' : 'text-[var(--text-muted)]',
                )}
              >
                {count429}
              </div>
            </div>
            <div className="px-5 py-3 flex items-baseline justify-between sm:block">
              <span className="text-xs text-[var(--text-muted)]">Not found (404)</span>
              <div
                className={cn(
                  'text-lg font-medium tabular-nums sm:mt-1',
                  count404 > 0 ? 'text-[var(--semantic-negative)]' : 'text-[var(--text-muted)]',
                )}
              >
                {count404}
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Failed Upload Drafts Section (if any) */}
      {failedDrafts.length > 0 && (
        <section aria-label="Failed upload drafts" className="mt-6 space-y-3">
          <h2 className="text-sm font-medium text-[var(--text-primary)]">Failed upload drafts</h2>
          <div className="space-y-2">
            {failedDrafts.map((draft) => {
              const display = getIngestDisplay(draft);
              return (
                <div
                  key={draft.ingest_id}
                  className="rounded-xl border border-[rgba(229,72,77,0.35)] bg-[var(--bg-card)] px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs font-sans"
                >
                  <div className="min-w-0 space-y-1">
                    <div className="flex items-center gap-2 min-w-0">
                      <p className="font-medium text-[var(--text-primary)] truncate">
                        {draft.title || draft.sources[0]?.original_filename || 'Knowledge upload'}
                      </p>
                      <span className="inline-flex items-center rounded-full border border-[rgba(229,72,77,0.35)] bg-[rgba(229,72,77,0.1)] px-2 py-0.5 text-[11px] font-medium text-[var(--semantic-negative-text,#ff8a8d)] shrink-0">
                        {display.displayStage}
                      </span>
                    </div>
                    <p className="text-[var(--semantic-negative-text,#ff8a8d)]">
                      {display.displayMessage}
                    </p>
                  </div>
                  <div className="flex items-center gap-2 shrink-0">
                    {display.canRetry && (
                      <button
                        type="button"
                        disabled={busyDraftId === draft.ingest_id}
                        onClick={() => void handleRetryFailedDraft(draft.ingest_id)}
                        className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 bg-[var(--btn-primary-bg)] text-[var(--btn-primary-ink)] font-medium cursor-pointer disabled:opacity-50"
                      >
                        <RefreshCw className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                        <span>Retry</span>
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={busyDraftId === draft.ingest_id}
                      onClick={() =>
                        void handleDiscardFailedDraft(draft.ingest_id, draft.review_revision)
                      }
                      className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 border border-[var(--border-hairline)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer disabled:opacity-50"
                    >
                      <Trash2 className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                      <span>Discard</span>
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* Filter and Search Bar */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3 my-6">
        <div className="relative flex-1 max-w-md">
          <Search
            className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-[var(--text-muted)]"
            strokeWidth={2}
          />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search"
            aria-label="Search failed scrapes"
            className={cn(
              'w-full h-9 pl-9 pr-3 rounded-lg text-sm bg-[var(--bg-raised)] text-[var(--text-primary)]',
              'border border-[var(--border-hairline)] placeholder:text-[var(--text-muted)]',
              'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
            )}
          />
        </div>

        <div className="flex items-center gap-2 overflow-x-auto">
          {(['ALL', '403', '429', '404'] as const).map((filter) => (
            <button
              key={filter}
              type="button"
              onClick={() => setSelectedFilter(filter)}
              className={cn(
                'h-8 px-3 rounded-lg text-xs font-medium whitespace-nowrap cursor-pointer tabular-nums',
                'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
                selectedFilter === filter
                  ? 'bg-[var(--bg-raised)] text-[var(--text-primary)] border border-[var(--border-strong)]'
                  : 'bg-transparent text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-card)] border border-transparent',
              )}
            >
              {FILTER_LABELS[filter]}
            </button>
          ))}
        </div>
      </div>

      {/* Triage Table / Queue Container */}
      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] overflow-hidden">
        {deadReportsQuery.isLoading ? (
          <div className="py-16 flex flex-col items-center gap-2 text-xs text-[var(--text-muted)]">
            <Loader2 className="w-5 h-5 animate-spin" strokeWidth={2} aria-hidden="true" />
            <span>Loading failed ingestions...</span>
          </div>
        ) : deadReportsQuery.isError ? (
          <div role="alert" className="p-6 space-y-3 text-sm">
            <div className="flex items-start gap-2 text-[var(--semantic-negative-text,#ff8a8d)]">
              <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" strokeWidth={2} aria-hidden="true" />
              <span>
                {deadReportsQuery.error instanceof Error
                  ? deadReportsQuery.error.message
                  : 'Unable to load failed ingestions.'}
              </span>
            </div>
            <button
              type="button"
              onClick={() => void deadReportsQuery.refetch()}
              className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--text-primary)] cursor-pointer"
            >
              <RefreshCw className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
              <span>Retry</span>
            </button>
          </div>
        ) : filteredItems.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-[var(--border-hairline)] bg-[var(--bg-rail)] text-xs text-[var(--text-muted)]">
                  <th className="py-3 px-4 font-medium">Source</th>
                  <th className="py-3 px-4 font-medium">Status</th>
                  <th className="py-3 px-4 font-medium">Diagnostics</th>
                  <th className="py-3 px-4 font-medium text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-hairline)]">
                {filteredItems.map((item) => (
                  <TriageItemRow key={item.id} item={item} onResolve={handleOpenResolve} />
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          /* Honest Empty State */
          <div className="wm-empty-enter py-16 px-4 text-center space-y-3">
            <div className="w-10 h-10 mx-auto rounded-lg bg-[var(--semantic-positive-soft)] text-[var(--semantic-positive)] border border-[var(--semantic-positive-border)] flex items-center justify-center">
              <CheckCircle2 className="w-4 h-4" strokeWidth={2} />
            </div>
            <h3 className="text-sm font-medium text-[var(--text-primary)]">
              No failed ingestions.
            </h3>
            <p className="text-xs text-[var(--text-secondary)] max-w-sm mx-auto">
              {searchQuery || selectedFilter !== 'ALL'
                ? 'No items match your current filter.'
                : 'Any blocked scrapes or failed ingestions requiring manual recovery will appear here.'}
            </p>
          </div>
        )}
      </div>

      {/* Manual Paste Modal */}
      <ManualPasteModal
        isOpen={isModalOpen}
        item={selectedItem}
        onClose={() => {
          setIsModalOpen(false);
        }}
        onSuccess={handleResolveSuccess}
      />
    </div>
  );
}
