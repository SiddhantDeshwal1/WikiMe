'use client';

import React, { useState } from 'react';
import {
  ShieldAlert,
  AlertTriangle,
  Clock,
  AlertCircle,
  RotateCcw,
  CheckCircle2,
  Filter,
  Search,
  RefreshCw,
  Terminal,
} from 'lucide-react';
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

/**
 * TriageDashboard
 *
 * Specifications:
 * - Header: "Dead-Letter Scraping Triage"
 * - Subtext: "Recover failed scrapes via manual paste without CAPTCHA bypasses"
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
    <div className="min-h-full bg-black text-[#EDEDED] pt-6 md:pt-16 pb-12 px-4 sm:px-8 max-w-7xl mx-auto">
      {/* Header Section */}
      <div className="pb-6 border-b border-[#1F1F1F]">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="p-2 rounded-xl bg-amber-500/10 text-amber-400 border border-amber-500/20">
                <ShieldAlert className="w-5 h-5" />
              </span>
              <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-[#EDEDED]">
                Dead-Letter Scraping Triage
              </h1>
              <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-[#111111] border border-[#242424] text-[11px] font-mono text-[#888888]">
                <span className="w-1.5 h-1.5 rounded-full bg-amber-400/80" aria-hidden="true" />
                MVP Preview
              </span>
            </div>
            <p className="mt-1.5 text-sm text-[#888888]">
              Recover failed scrapes via manual paste without CAPTCHA bypasses. Displaying sample
              items while automated scraping recovery is deferred in this MVP release.
            </p>
          </div>

          {/* Reset / Reload Button */}
          {items.length < INITIAL_MOCK_FAILED_ITEMS.length && (
            <button
              type="button"
              onClick={handleResetMockItems}
              className={cn(
                'inline-flex items-center gap-2 px-3.5 py-1.5 rounded-lg text-xs font-medium',
                'bg-[#161616] hover:bg-[#202020] text-[#B4B4B4] hover:text-[#EDEDED]',
                'border border-[#2A2A2A] transition-colors self-start sm:self-center',
              )}
            >
              <RefreshCw className="w-3.5 h-3.5 text-[#63A8F8]" />
              <span>Reset Mock Queue ({INITIAL_MOCK_FAILED_ITEMS.length})</span>
            </button>
          )}
        </div>

        {/* Metrics Summary Cards */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 mt-6">
          <div className="p-3.5 rounded-xl bg-[#0F0F0F] border border-[#1F1F1F]">
            <span className="text-[11px] font-mono uppercase text-[#777777]">Queue Length</span>
            <div className="text-xl font-bold text-[#EDEDED] mt-1">{items.length}</div>
          </div>
          <div className="p-3.5 rounded-xl bg-[#0F0F0F] border border-[#1F1F1F]">
            <span className="text-[11px] font-mono uppercase text-amber-400/80">
              403 Bot Blocks
            </span>
            <div className="text-xl font-bold text-amber-400 mt-1">{count403}</div>
          </div>
          <div className="p-3.5 rounded-xl bg-[#0F0F0F] border border-[#1F1F1F]">
            <span className="text-[11px] font-mono uppercase text-orange-400/80">
              429 Rate Limits
            </span>
            <div className="text-xl font-bold text-orange-400 mt-1">{count429}</div>
          </div>
          <div className="p-3.5 rounded-xl bg-[#0F0F0F] border border-[#1F1F1F]">
            <span className="text-[11px] font-mono uppercase text-rose-400/80">404 Not Found</span>
            <div className="text-xl font-bold text-rose-400 mt-1">{count404}</div>
          </div>
        </div>
      </div>

      {/* Filter and Search Bar */}
      <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3 my-6">
        {/* Search */}
        <div className="relative flex-1 max-w-md">
          <Search className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-[#666666]" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Search by URL, error code, or message..."
            className={cn(
              'w-full pl-9 pr-3.5 py-1.5 rounded-lg text-xs bg-[#111111] text-[#EDEDED]',
              'border border-[#242424] placeholder:text-[#555555] focus:outline-none focus:border-[#63A8F8]/60',
            )}
          />
        </div>

        {/* Filter Pills */}
        <div className="flex items-center gap-1.5 overflow-x-auto">
          {(['ALL', '403', '429', '404'] as const).map((filter) => (
            <button
              key={filter}
              type="button"
              onClick={() => setSelectedFilter(filter)}
              className={cn(
                'px-3 py-1 rounded-lg text-xs font-medium transition-colors whitespace-nowrap',
                selectedFilter === filter
                  ? 'bg-[#222222] text-[#EDEDED] border border-[#3A3A3A]'
                  : 'bg-transparent text-[#777777] hover:text-[#B4B4B4] border border-transparent',
              )}
            >
              {filter === 'ALL' ? 'All Codes' : `HTTP_${filter}`}
            </button>
          ))}
        </div>
      </div>

      {/* Triage Table / Queue Container */}
      <div className="rounded-2xl border border-[#1F1F1F] bg-[#0A0A0A] overflow-hidden shadow-xl">
        {filteredItems.length > 0 ? (
          <div className="overflow-x-auto">
            <table className="w-full text-left border-collapse">
              <thead>
                <tr className="border-b border-[#1F1F1F] bg-[#0D0D0D] text-[11px] font-mono uppercase text-[#777777]">
                  <th className="py-3 px-4 font-medium">Failed Target Source</th>
                  <th className="py-3 px-4 font-medium">Error Code</th>
                  <th className="py-3 px-4 font-medium">Diagnostics</th>
                  <th className="py-3 px-4 font-medium text-right">Action</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#161616]">
                {filteredItems.map((item) => (
                  <TriageItemRow key={item.id} item={item} onResolve={handleOpenResolve} />
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          /* Empty State */
          <div className="py-16 px-4 text-center space-y-3">
            <div className="w-12 h-12 mx-auto rounded-full bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 flex items-center justify-center">
              <CheckCircle2 className="w-6 h-6" />
            </div>
            <h3 className="text-base font-semibold text-[#EDEDED]">Queue Clean & Triaged</h3>
            <p className="text-xs text-[#888888] max-w-sm mx-auto">
              All failed scrapes have been resolved via manual paste or dismissed. No pending
              dead-letter jobs.
            </p>
            {items.length === 0 && (
              <button
                type="button"
                onClick={handleResetMockItems}
                className="mt-4 px-4 py-1.5 rounded-lg text-xs font-medium bg-[#1F1F1F] hover:bg-[#282828] text-[#EDEDED] border border-[#333333] transition-colors"
              >
                Reload Mock Scrapes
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
          setSelectedItem(null);
        }}
        onSuccess={handleResolveSuccess}
      />
    </div>
  );
}
