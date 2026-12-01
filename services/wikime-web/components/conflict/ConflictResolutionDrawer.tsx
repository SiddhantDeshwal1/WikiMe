'use client';

import React, { useState } from 'react';
import {
  GitMerge,
  Trash2,
  Copy,
  XCircle,
  ExternalLink,
  Calendar,
  AlertTriangle,
  Sparkles,
  CheckCircle2,
  Layers,
  ArrowRightLeft,
  RefreshCw,
} from 'lucide-react';
import { toast } from 'sonner';
import { cn } from '@/lib/utils';
import type { ConflictItemDTO, ConflictResolutionAction, ConflictType } from '@/lib/dtos';

export const INITIAL_MOCK_CONFLICTS: ConflictItemDTO[] = [
  {
    conflict_id: 'cnf_3301',
    conflict_type: 'HIGH_PARTIAL_OVERLAP',
    similarity_score: 0.89,
    reason:
      '89% semantic overlap detected with existing note "Event Gateway Ingress Guide". Contrasting keep-alive specs.',
    detected_at: '2026-10-11T14:10:00Z',
    existing_record: {
      item_id: 'mem_88',
      title: 'Event Gateway Ingress Guide',
      summary: 'Production specifications for SSE gateway ingress buffering and chunked transfer.',
      content:
        'Configure gateway proxy buffering off and set chunked transfer encoding for all streaming connections.\nWorker thread pool should reserve a minimum of 4 dedicated SSE workers.\nDisable client-side polling fallbacks to reduce upstream load.',
      source_url: 'https://internal.wiki/arch/sse-ingress',
      indexed_at: '2026-09-01T10:00:00Z',
    },
    incoming_record: {
      item_id: 'mem_99',
      title: 'SSE Gateway Protocol v2 & Keep-Alive Tuning',
      summary:
        'Updated event-stream protocol with 15-second heartbeat comments to prevent edge timeouts.',
      content:
        'Implement 15-second keep-alive comments (: keep-alive) in all SSE event streams to prevent client timeouts at AWS ALB/Cloudflare edges.\nWorker thread pool sizing should scale dynamically based on active TCP socket counts.\nProxy buffering remains strictly disabled.',
      source_url: 'https://internal.wiki/arch/sse-ingress-v2',
      submitted_at: '2026-10-11T14:09:50Z',
    },
  },
  {
    conflict_id: 'cnf_3302',
    conflict_type: 'FACTUAL_CONTRADICTION',
    similarity_score: 0.82,
    reason: 'Factual contradiction regarding recommended client state library.',
    detected_at: '2026-10-12T09:25:00Z',
    existing_record: {
      item_id: 'mem_102',
      title: 'Frontend State Management Strategy (Legacy)',
      summary: 'Legacy RFC prescribing Redux Toolkit for complex global state.',
      content:
        'Standardize on Redux Toolkit for all application state slices. All server cache must go through RTK Query to maintain a single global store hierarchy.',
      source_url: 'https://internal.wiki/frontend/rfc-state-2025',
      indexed_at: '2025-11-15T08:00:00Z',
    },
    incoming_record: {
      item_id: 'mem_109',
      title: 'WikiMe 2026 State Standard: Zustand + TanStack Query',
      summary: 'Architectural mandate separating client store from server queries.',
      content:
        'Decouple client UI state and server caching entirely.\nClient State: lightweight Zustand stores with in-memory JWT.\nServer State: TanStack Query v5 with optimistic mutations and automatic cache invalidation.',
      source_url: 'https://internal.wiki/frontend/rfc-state-2026',
      submitted_at: '2026-10-12T09:20:00Z',
    },
  },
];

export interface ConflictResolutionDrawerProps {
  conflicts?: ConflictItemDTO[];
  onActionComplete?: (conflictId: string, action: ConflictResolutionAction) => void;
  className?: string;
}

function renderConflictBadge(type: ConflictType) {
  switch (type) {
    case 'HIGH_PARTIAL_OVERLAP':
      return (
        <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-mono font-semibold bg-amber-500/10 text-amber-400 border border-amber-500/30">
          <AlertTriangle className="w-3 h-3 text-amber-400" />
          <span>HIGH_PARTIAL_OVERLAP</span>
        </span>
      );
    case 'FACTUAL_CONTRADICTION':
      return (
        <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-mono font-semibold bg-rose-500/10 text-rose-400 border border-rose-500/30">
          <AlertTriangle className="w-3 h-3 text-rose-400" />
          <span>FACTUAL_CONTRADICTION</span>
        </span>
      );
    case 'EXACT_OVERLAP':
    default:
      return (
        <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-mono font-semibold bg-blue-500/10 text-blue-400 border border-blue-500/30">
          <Layers className="w-3 h-3 text-blue-400" />
          <span>EXACT_OVERLAP</span>
        </span>
      );
  }
}

function formatDate(iso: string): string {
  try {
    return new Date(iso).toLocaleDateString(undefined, {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  } catch {
    return iso;
  }
}

/**
 * ConflictResolutionDrawer
 *
 * Side-by-side reconciliation interface:
 * - Left pane: Existing Memory (Title, Source, Timestamp, Content body)
 * - Right pane: Incoming Claim (Title, Conflict type badge: HIGH_PARTIAL_OVERLAP, Similarity score 89%, Content body)
 * - Action bar with 4 buttons:
 *   1. OVERWRITE_OLD (destructive red border)
 *   2. STORE_DUPLICATE (neutral)
 *   3. SYNTHESIZE_MERGE (accent blue #63A8F8)
 *   4. DISCARD_NEW (neutral)
 * - On action click:
 *   - toast confirming action taken
 *   - removes conflict from list optimistically
 */
export function ConflictResolutionDrawer({
  conflicts: initialPropConflicts,
  onActionComplete,
  className,
}: ConflictResolutionDrawerProps) {
  const [conflicts, setConflicts] = useState<ConflictItemDTO[]>(
    initialPropConflicts || INITIAL_MOCK_CONFLICTS,
  );
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [isProcessing, setIsProcessing] = useState(false);

  const activeConflict: ConflictItemDTO | undefined = conflicts[selectedIndex] || conflicts[0];

  const handleResolve = async (action: ConflictResolutionAction) => {
    if (!activeConflict) return;

    const conflictId = activeConflict.conflict_id;
    setIsProcessing(true);

    let feedbackTitle = '';
    let feedbackDesc = '';

    switch (action) {
      case 'OVERWRITE_OLD':
        feedbackTitle = 'Existing memory overwritten';
        feedbackDesc = `Purged "${activeConflict.existing_record.title}" and saved incoming claim.`;
        break;
      case 'STORE_DUPLICATE':
        feedbackTitle = 'Stored as independent duplicate';
        feedbackDesc = 'Both memories will be preserved separately in vector storage.';
        break;
      case 'SYNTHESIZE_MERGE':
        feedbackTitle = 'AI Synthesizer Merge Enqueued';
        feedbackDesc = 'Consolidating both claims into unified memory entity.';
        break;
      case 'DISCARD_NEW':
        feedbackTitle = 'Incoming claim discarded';
        feedbackDesc = `Preserved original memory "${activeConflict.existing_record.title}".`;
        break;
    }

    // Instant optimistic notification
    toast.success(feedbackTitle, { description: feedbackDesc });

    // Optimistically remove from list
    setConflicts((prev) => {
      const next = prev.filter((c) => c.conflict_id !== conflictId);
      return next;
    });

    if (selectedIndex >= conflicts.length - 1) {
      setSelectedIndex(Math.max(0, conflicts.length - 2));
    }

    onActionComplete?.(conflictId, action);

    // Asynchronously dispatch to backend
    try {
      await fetch(`/api/v1/conflicts/${conflictId}/resolve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action }),
      }).catch((err) => {
        console.warn('Background conflict resolve fallback:', err);
      });
    } catch {
      // Offline fallback
    } finally {
      setIsProcessing(false);
    }
  };

  const handleResetMock = () => {
    setConflicts(INITIAL_MOCK_CONFLICTS);
    setSelectedIndex(0);
  };

  return (
    <div
      className={cn(
        'min-h-full bg-black text-[#EDEDED] pt-6 md:pt-16 pb-12 px-4 sm:px-8 max-w-7xl mx-auto',
        className,
      )}
    >
      {/* Header */}
      <div className="pb-6 border-b border-[#1F1F1F]">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <div className="flex flex-wrap items-center gap-2.5">
              <span className="p-2 rounded-xl bg-[#63A8F8]/10 text-[#63A8F8] border border-[#63A8F8]/20">
                <ArrowRightLeft className="w-5 h-5" />
              </span>
              <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-[#EDEDED]">
                Knowledge Conflict Reconciliation
              </h1>
              <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full bg-[#111111] border border-[#242424] text-[11px] font-mono text-[#888888]">
                <span className="w-1.5 h-1.5 rounded-full bg-[#63A8F8]/80" aria-hidden="true" />
                MVP Preview
              </span>
            </div>
            <p className="mt-1.5 text-sm text-[#888888]">
              Side-by-side reconciliation for overlapping or contradictory memory entities. Using
              sample conflicts while automated conflict detection is deferred in this MVP release.
            </p>
          </div>

          {/* Reset Queue if items were resolved */}
          {conflicts.length < INITIAL_MOCK_CONFLICTS.length && (
            <button
              type="button"
              onClick={handleResetMock}
              className="inline-flex items-center gap-2 px-3.5 py-1.5 rounded-lg text-xs font-medium bg-[#161616] hover:bg-[#202020] text-[#B4B4B4] hover:text-[#EDEDED] border border-[#2A2A2A] transition-colors self-start sm:self-center"
            >
              <RefreshCw className="w-3.5 h-3.5 text-[#63A8F8]" />
              <span>Reset Conflicts ({INITIAL_MOCK_CONFLICTS.length})</span>
            </button>
          )}
        </div>

        {/* Conflicts Selector Tabs if multiple */}
        {conflicts.length > 0 && (
          <div className="flex items-center gap-2 mt-6 overflow-x-auto pb-1">
            <span className="text-xs font-mono text-[#777777] uppercase mr-2">Pending:</span>
            {conflicts.map((c, idx) => (
              <button
                key={c.conflict_id}
                type="button"
                onClick={() => setSelectedIndex(idx)}
                className={cn(
                  'px-3.5 py-1.5 rounded-lg text-xs font-medium transition-all duration-150 flex items-center gap-2',
                  selectedIndex === idx
                    ? 'bg-[#1E1E1E] text-[#EDEDED] border border-[#3A3A3A] shadow-sm'
                    : 'bg-[#111111] text-[#888888] hover:text-[#CCCCCC] border border-[#222222]',
                )}
              >
                <span>
                  {c.conflict_type === 'FACTUAL_CONTRADICTION' ? 'Contradiction' : 'Overlap'}
                </span>
                <span className="font-mono text-[10px] text-[#63A8F8]">
                  {Math.round(c.similarity_score * 100)}%
                </span>
              </button>
            ))}
          </div>
        )}
      </div>

      {activeConflict ? (
        <div className="mt-8 space-y-6">
          {/* Reason Banner */}
          <div className="p-3.5 rounded-xl bg-[#111111] border border-[#242424] flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
            <div className="flex items-start sm:items-center gap-2 text-[#CCCCCC]">
              <Sparkles className="w-4 h-4 shrink-0 text-[#63A8F8] mt-0.5 sm:mt-0" />
              <span>{activeConflict.reason}</span>
            </div>
            <span className="font-mono text-[11px] text-[#777777] shrink-0">
              Detected: {formatDate(activeConflict.detected_at)}
            </span>
          </div>

          {/* Side-by-Side Comparison Container */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Left Pane: Existing Memory */}
            <div className="flex flex-col rounded-2xl bg-[#0D0D0D] border border-[#242424] overflow-hidden shadow-xl">
              {/* Left Pane Header */}
              <div className="px-5 py-4 border-b border-[#1F1F1F] bg-[#121212] flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-[#888888]" />
                  <span className="text-xs font-mono uppercase tracking-wider text-[#A6A6A6]">
                    Existing Memory
                  </span>
                </div>
                <div className="flex items-center gap-1.5 text-[11px] font-mono text-[#777777]">
                  <Calendar className="w-3 h-3" />
                  <span>Indexed: {formatDate(activeConflict.existing_record.indexed_at)}</span>
                </div>
              </div>

              {/* Left Pane Body */}
              <div className="p-5 flex-1 space-y-4">
                <div>
                  <h3 className="text-base font-semibold text-[#EDEDED] leading-snug">
                    {activeConflict.existing_record.title}
                  </h3>
                  {activeConflict.existing_record.source_url && (
                    <a
                      href={activeConflict.existing_record.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 mt-1 text-xs font-mono text-[#63A8F8] hover:underline"
                    >
                      <span className="truncate max-w-xs">
                        {activeConflict.existing_record.source_url}
                      </span>
                      <ExternalLink className="w-3 h-3 flex-shrink-0" />
                    </a>
                  )}
                </div>

                <div className="p-3 rounded-lg bg-[#141414] border border-[#222222] text-xs text-[#999999] italic">
                  Summary: {activeConflict.existing_record.summary}
                </div>

                <div>
                  <span className="block text-[11px] font-mono uppercase text-[#666666] mb-1.5">
                    Stored Content Body
                  </span>
                  <div className="p-4 rounded-xl bg-[#141414] border border-[#222222] text-xs font-mono leading-relaxed text-[#D4D4D4] whitespace-pre-wrap">
                    {activeConflict.existing_record.content}
                  </div>
                </div>
              </div>
            </div>

            {/* Right Pane: Incoming Claim */}
            <div className="flex flex-col rounded-2xl bg-[#0D0D0D] border border-[#242424] overflow-hidden shadow-xl">
              {/* Right Pane Header */}
              <div className="px-5 py-4 border-b border-[#1F1F1F] bg-[#121212] flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="w-2 h-2 rounded-full bg-[#63A8F8]" />
                  <span className="text-xs font-mono uppercase tracking-wider text-[#63A8F8]">
                    Incoming Claim
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {renderConflictBadge(activeConflict.conflict_type)}
                  <span className="px-2 py-0.5 rounded-full text-[11px] font-mono font-medium bg-[#63A8F8]/15 text-[#63A8F8] border border-[#63A8F8]/30">
                    Similarity: {Math.round(activeConflict.similarity_score * 100)}%
                  </span>
                </div>
              </div>

              {/* Right Pane Body */}
              <div className="p-5 flex-1 space-y-4">
                <div>
                  <h3 className="text-base font-semibold text-[#EDEDED] leading-snug">
                    {activeConflict.incoming_record.title}
                  </h3>
                  {activeConflict.incoming_record.source_url && (
                    <a
                      href={activeConflict.incoming_record.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1 mt-1 text-xs font-mono text-[#63A8F8] hover:underline"
                    >
                      <span className="truncate max-w-xs">
                        {activeConflict.incoming_record.source_url}
                      </span>
                      <ExternalLink className="w-3 h-3 flex-shrink-0" />
                    </a>
                  )}
                </div>

                <div className="p-3 rounded-lg bg-[#141414] border border-[#222222] text-xs text-[#999999] italic">
                  Summary: {activeConflict.incoming_record.summary}
                </div>

                <div>
                  <span className="block text-[11px] font-mono uppercase text-[#666666] mb-1.5">
                    Incoming Content Body
                  </span>
                  <div className="p-4 rounded-xl bg-[#141414] border border-[#222222] text-xs font-mono leading-relaxed text-[#D4D4D4] whitespace-pre-wrap">
                    {activeConflict.incoming_record.content}
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Action Bar with 4 Required Buttons */}
          <div className="p-5 rounded-2xl bg-[#0E0E0E] border border-[#242424] shadow-2xl">
            <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3">
              <span className="text-xs text-[#777777] font-mono">
                Select resolution strategy for this conflict:
              </span>

              <div className="grid grid-cols-2 sm:flex sm:items-center gap-2.5">
                {/* 1. OVERWRITE_OLD (destructive red border) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('OVERWRITE_OLD')}
                  className={cn(
                    'flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium',
                    'border border-rose-500/60 text-rose-400 bg-rose-500/5 hover:bg-rose-500/15',
                    'transition-all duration-150 active:scale-95 cursor-pointer disabled:opacity-50',
                  )}
                  title="Purge older record; store incoming claim"
                >
                  <Trash2 className="w-3.5 h-3.5 text-rose-400" />
                  <span>OVERWRITE_OLD</span>
                </button>

                {/* 2. STORE_DUPLICATE (neutral) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('STORE_DUPLICATE')}
                  className={cn(
                    'flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium',
                    'border border-[#333333] text-[#CCCCCC] bg-[#161616] hover:bg-[#202020] hover:text-[#EDEDED]',
                    'transition-all duration-150 active:scale-95 cursor-pointer disabled:opacity-50',
                  )}
                  title="Retain both records independently in vector storage"
                >
                  <Copy className="w-3.5 h-3.5 text-[#888888]" />
                  <span>STORE_DUPLICATE</span>
                </button>

                {/* 3. SYNTHESIZE_MERGE (accent blue #63A8F8) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('SYNTHESIZE_MERGE')}
                  className={cn(
                    'flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl text-xs font-semibold',
                    'bg-[#63A8F8] text-black hover:bg-[#7db4f9] shadow-md shadow-[#63A8F8]/25',
                    'transition-all duration-150 active:scale-95 cursor-pointer disabled:opacity-50',
                  )}
                  title="Command AI Synthesizer to merge both into consolidated entity"
                >
                  <GitMerge className="w-3.5 h-3.5" />
                  <span>SYNTHESIZE_MERGE</span>
                </button>

                {/* 4. DISCARD_NEW (neutral) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('DISCARD_NEW')}
                  className={cn(
                    'flex items-center justify-center gap-1.5 px-3.5 py-2 rounded-xl text-xs font-medium',
                    'border border-[#333333] text-[#CCCCCC] bg-[#161616] hover:bg-[#202020] hover:text-[#EDEDED]',
                    'transition-all duration-150 active:scale-95 cursor-pointer disabled:opacity-50',
                  )}
                  title="Reject incoming claim, preserving existing record"
                >
                  <XCircle className="w-3.5 h-3.5 text-[#888888]" />
                  <span>DISCARD_NEW</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      ) : (
        /* Empty State */
        <div className="mt-12 py-20 px-4 rounded-2xl border border-[#1F1F1F] bg-[#0A0A0A] text-center space-y-3">
          <div className="w-12 h-12 mx-auto rounded-full bg-emerald-500/10 text-emerald-400 border border-emerald-500/20 flex items-center justify-center">
            <CheckCircle2 className="w-6 h-6" />
          </div>
          <h3 className="text-base font-semibold text-[#EDEDED]">No Pending Knowledge Conflicts</h3>
          <p className="text-xs text-[#888888] max-w-md mx-auto">
            All detected semantic overlaps and factual contradictions have been reconciled. Your
            knowledge graph is synchronized.
          </p>
          <button
            type="button"
            onClick={handleResetMock}
            className="mt-4 px-4 py-2 rounded-xl text-xs font-medium bg-[#1F1F1F] hover:bg-[#282828] text-[#EDEDED] border border-[#333333] transition-colors"
          >
            Reload Sample Conflicts
          </button>
        </div>
      )}
    </div>
  );
}
