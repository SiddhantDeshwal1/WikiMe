'use client';

import React, { useState } from 'react';
import { CheckCircle2, Search, RefreshCw } from 'lucide-react';
import { cn } from '@/lib/utils';
import { TriageItemRow } from './TriageItemRow';
import { ManualPasteModal } from './ManualPasteModal';
import type { DeadReportDTO } from '@/lib/dtos';

export const INITIAL_MOCK_FAILED_ITEMS: DeadReportDTO[] = [
  {
    id: 'dlq_001',
    user_id: 'usr_man37',
    source_url:
      'https://www.bloomberg.com/news/articles/2026-10-15/deep-learning-advancements-in-reasoning-models',
    error_code: 'HTTP_403_BOT_BLOCK',
    error_message:
      'Cloudflare Turnstile challenge intercepted; automated scraping halted per zero-bypass security rule.',
    retry_count: 3,
    failed_at: new Date(Date.now() - 1000 * 60 * 18).toISOString(), // 18 mins ago
    status: 'SCRAPE_FAILED',
  },
  {
    id: 'dlq_002',
    user_id: 'usr_man37',
    source_url: 'https://twitter.com/karpathy/status/1848123987123948',
    error_code: 'HTTP_429',
    error_message:
      'Rate limit exceeded on upstream platform syndication endpoint. Backoff threshold exhausted.',
    retry_count: 5,
    failed_at: new Date(Date.now() - 1000 * 60 * 75).toISOString(), // 1.25 hours ago
    status: 'SCRAPE_FAILED',
  },
  {
    id: 'dlq_003',
    user_id: 'usr_man37',
    source_url: 'https://techcrunch.com/2026/09/20/distributed-rag-architectures-at-scale',
    error_code: 'HTTP_404',
    error_message: 'Target web resource returned 404 Not Found or URL slug was permanently moved.',
    retry_count: 2,
    failed_at: new Date(Date.now() - 1000 * 60 * 180).toISOString(), // 3 hours ago
    status: 'SCRAPE_FAILED',
  },
];

const FILTER_LABELS: Record<'ALL' | '403' | '429' | '404', string> = {
  ALL: 'All',
  '403': '403',
  '429': '429',
  '404': '404',
};

/**
 * TriageDashboard
 *
 * Specifications:
 * - Header: "Dead-Letter Scraping Triage"
 * - Subtext: "Recover failed scrapes by pasting source text directly"
 * - Table of 3 mock failed items
 * - Resolving an item removes it from list optimistically
 */
export function TriageDashboard() {
  const [items, setItems] = useState<DeadReportDTO[]>(INITIAL_MOCK_FAILED_ITEMS);
  const [selectedItem, setSelectedItem] = useState<DeadReportDTO | null>(null);
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedFilter, setSelectedFilter] = useState<'ALL' | '403' | '429' | '404'>('ALL');

  const handleOpenResolve = (item: DeadReportDTO) => {
    setSelectedItem(item);
    setIsModalOpen(true);
  };

  const handleResolveSuccess = (resolvedId: string) => {
    setItems((prev) => prev.filter((item) => item.id !== resolvedId));
  };

  const handleResetMockItems = () => {
    setItems(INITIAL_MOCK_FAILED_ITEMS);
  };

  // Filtered items
  const filteredItems = items.filter((item) => {
    const matchesSearch =
      item.source_url.toLowerCase().includes(searchQuery.toLowerCase()) ||
      item.error_code.toLowerCase().includes(searchQuery.toLowerCase()) ||
      item.error_message.toLowerCase().includes(searchQuery.toLowerCase());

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
              Recover failed scrapes by pasting source text directly
            </p>
          </div>

          {/* Reset / Reload Button */}
          {items.length < INITIAL_MOCK_FAILED_ITEMS.length && (
            <button
              type="button"
              onClick={handleResetMockItems}
              className={cn(
                'inline-flex items-center gap-2 h-8 px-3 rounded-lg text-xs font-medium',
                'bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] text-[var(--text-primary)]',
                'border border-[var(--border-hairline)] hover:border-[var(--border-strong)] cursor-pointer self-start sm:self-center',
                'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
              )}
            >
              <RefreshCw className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
              <span>
                Reset queue{' '}
                <span className="tabular-nums text-[var(--text-muted)]">
                  ({INITIAL_MOCK_FAILED_ITEMS.length})
                </span>
              </span>
            </button>
          )}
        </div>

        {/* Unified Asymmetric Summary Strip */}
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

      {/* Filter and Search Bar */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3 my-6">
        {/* Search */}
        <div className="relative flex-1 max-w-md">
          <Search
            className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-[var(--text-muted)]"
            strokeWidth={1.5}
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

        {/* Filter Buttons */}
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
        {filteredItems.length > 0 ? (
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
          /* Empty State */
          <div className="py-16 px-4 text-center space-y-3">
            <div className="w-10 h-10 mx-auto rounded-lg bg-[var(--semantic-positive-soft)] text-[var(--semantic-positive)] border border-[var(--semantic-positive-border)] flex items-center justify-center">
              <CheckCircle2 className="w-4 h-4" strokeWidth={1.5} />
            </div>
            <h3 className="text-sm font-medium text-[var(--text-primary)]">Queue clear</h3>
            <p className="text-xs text-[var(--text-secondary)] max-w-sm mx-auto">
              All failed scrapes have been resolved or dismissed
            </p>
            {items.length === 0 && (
              <button
                type="button"
                onClick={handleResetMockItems}
                className={cn(
                  'mt-4 h-8 px-3 rounded-lg text-xs font-medium cursor-pointer',
                  'bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] text-[var(--text-primary)]',
                  'border border-[var(--border-hairline)] hover:border-[var(--border-strong)]',
                  'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
                )}
              >
                Reload sample queue
              </button>
            )}
          </div>
        )}
      </div>

      {/* Manual Paste Modal */}
      <ManualPasteModal
        isOpen={isModalOpen}
        item={selectedItem}
        onClose={() => {
          setIsModalOpen(false);
          // Retain the last item while Radix completes the exit animation.
        }}
        onSuccess={handleResolveSuccess}
      />
    </div>
  );
}
