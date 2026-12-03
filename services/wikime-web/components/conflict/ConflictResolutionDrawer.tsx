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
  CheckCircle2,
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
        <span className="inline-flex items-center px-2 py-0.5 rounded-md text-xs font-mono bg-[#E09F3E]/12 text-[#E09F3E] border border-[#E09F3E]/30">
          Partial overlap
        </span>
      );
    case 'FACTUAL_CONTRADICTION':
      return (
        <span className="inline-flex items-center px-2 py-0.5 rounded-md text-xs font-mono bg-[#E5484D]/12 text-[#E5484D] border border-[#E5484D]/30">
          Contradiction
        </span>
      );
    case 'EXACT_OVERLAP':
    default:
      return (
        <span className="inline-flex items-center px-2 py-0.5 rounded-md text-xs font-mono bg-[#232325] text-[#A1A1A6] border border-[#EDEDED]/[0.08]">
          Exact overlap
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
 * - Left pane: Existing memory (Title, Source, Timestamp, Content body)
 * - Right pane: Incoming claim (Title, Conflict status tag, Similarity score, Content body)
 * - Action bar with 4 resolution actions:
 *   1. OVERWRITE_OLD (Overwrite old)
 *   2. STORE_DUPLICATE (Keep duplicate)
 *   3. DISCARD_NEW (Discard new)
 *   4. SYNTHESIZE_MERGE (Merge both)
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
        feedbackTitle = 'Merge enqueued';
        feedbackDesc = 'Consolidating both claims into a unified memory entity.';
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

  const transitionClass =
    'transition-[color,background-color,border-color,opacity,transform] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]';
  const focusRingClass =
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70';

  return (
    <div
      className={cn(
        'min-h-full bg-[#141415] text-[#EDEDED] pt-6 md:pt-12 pb-12 px-4 sm:px-8 max-w-7xl mx-auto',
        className,
      )}
    >
      {/* Header */}
      <div className="pb-6 border-b border-[#EDEDED]/[0.08]">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-[28px] leading-[1.15] font-medium tracking-tight text-[#EDEDED]">
              Knowledge conflict reconciliation
            </h1>
            <p className="mt-2 text-sm text-[#A1A1A6]">
              Compare colliding claims side by side before updating your index
            </p>
          </div>

          {/* Reset Queue if items were resolved */}
          {conflicts.length < INITIAL_MOCK_CONFLICTS.length && (
            <button
              type="button"
              onClick={handleResetMock}
              className={cn(
                'inline-flex items-center gap-2 h-8 px-3 rounded-lg text-xs font-medium tabular-nums self-start sm:self-center cursor-pointer',
                'bg-[#232325] hover:bg-[#2C2C2F] text-[#A1A1A6] hover:text-[#EDEDED] border border-[#EDEDED]/[0.08]',
                transitionClass,
                focusRingClass,
              )}
            >
              <RefreshCw className="w-4 h-4 text-[#85858B]" strokeWidth={1.5} />
              <span>Reset conflicts ({INITIAL_MOCK_CONFLICTS.length})</span>
            </button>
          )}
        </div>

        {/* Conflicts Selector Tabs if multiple */}
        {conflicts.length > 0 && (
          <div className="flex items-center gap-2 mt-6 overflow-x-auto pb-1">
            <span className="text-xs font-medium text-[#85858B] mr-1 shrink-0">Pending</span>
            {conflicts.map((c, idx) => {
              const isActive = selectedIndex === idx;
              return (
                <button
                  key={c.conflict_id}
                  type="button"
                  onClick={() => setSelectedIndex(idx)}
                  className={cn(
                    'rounded-lg h-8 px-3 text-xs font-medium inline-flex items-center gap-2 shrink-0 cursor-pointer border',
                    transitionClass,
                    focusRingClass,
                    isActive
                      ? 'bg-[#232325] text-[#EDEDED] border-[#EDEDED]/[0.14] border-l-2 border-l-[#E09F3E]'
                      : 'bg-[#19191B] text-[#A1A1A6] hover:text-[#EDEDED] hover:bg-[#232325] border-[#EDEDED]/[0.08]',
                  )}
                >
                  <span>
                    {c.conflict_type === 'FACTUAL_CONTRADICTION'
                      ? 'Contradiction'
                      : c.conflict_type === 'EXACT_OVERLAP'
                        ? 'Exact overlap'
                        : 'Partial overlap'}
                  </span>
                  <span
                    className={cn(
                      'font-mono text-xs tabular-nums',
                      isActive ? 'text-[#E09F3E]' : 'text-[#85858B]',
                    )}
                  >
                    {Math.round(c.similarity_score * 100)}%
                  </span>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {activeConflict ? (
        <div className="mt-6 space-y-6">
          {/* Reason Banner */}
          <div className="rounded-xl bg-[#19191B] border border-[#EDEDED]/[0.08] px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
            <div className="flex items-start sm:items-center gap-2.5 text-[#EDEDED]">
              <AlertTriangle
                className="w-4 h-4 shrink-0 text-[#E09F3E] mt-0.5 sm:mt-0"
                strokeWidth={1.5}
              />
              <span className="leading-relaxed">{activeConflict.reason}</span>
            </div>
            <span className="font-mono text-xs text-[#85858B] tabular-nums shrink-0">
              Detected {formatDate(activeConflict.detected_at)}
            </span>
          </div>

          {/* Side-by-Side Comparison Container */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Left Pane: Existing Memory */}
            <div className="flex flex-col rounded-xl bg-[#19191B] border border-[#EDEDED]/[0.08] overflow-hidden">
              {/* Left Pane Header */}
              <div className="px-5 py-3.5 border-b border-[#EDEDED]/[0.08] bg-[#141415]/60 flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-[#A1A1A6]">Existing memory</span>
                <div className="flex items-center gap-1.5 text-xs font-mono text-[#85858B] tabular-nums">
                  <Calendar className="w-4 h-4 text-[#85858B]" strokeWidth={1.5} />
                  <span>Indexed {formatDate(activeConflict.existing_record.indexed_at)}</span>
                </div>
              </div>

              {/* Left Pane Body */}
              <div className="p-5 flex-1 space-y-4">
                <div>
                  <h2 className="text-base font-medium text-[#EDEDED] leading-snug">
                    {activeConflict.existing_record.title}
                  </h2>
                  {activeConflict.existing_record.source_url && (
                    <a
                      href={activeConflict.existing_record.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={cn(
                        'inline-flex items-center gap-1.5 mt-1.5 text-xs font-mono text-[#E09F3E] hover:underline rounded',
                        focusRingClass,
                      )}
                    >
                      <span className="truncate max-w-xs">
                        {activeConflict.existing_record.source_url}
                      </span>
                      <ExternalLink className="w-4 h-4 shrink-0" strokeWidth={1.5} />
                    </a>
                  )}
                </div>

                <div className="text-[13px] leading-[1.5] text-[#A1A1A6] p-3 rounded-lg bg-[#141415] border border-[#EDEDED]/[0.08]">
                  {activeConflict.existing_record.summary}
                </div>

                <div>
                  <span className="block text-xs font-medium text-[#85858B] mb-2">
                    Stored content
                  </span>
                  <div className="p-4 rounded-lg bg-[#141415] border border-[#EDEDED]/[0.08] text-[13px] font-mono leading-relaxed text-[#EDEDED] whitespace-pre-wrap">
                    {activeConflict.existing_record.content}
                  </div>
                </div>
              </div>
            </div>

            {/* Right Pane: Incoming Claim */}
            <div className="flex flex-col rounded-xl bg-[#19191B] border border-[#EDEDED]/[0.08] overflow-hidden">
              {/* Right Pane Header */}
              <div className="px-5 py-3.5 border-b border-[#EDEDED]/[0.08] border-l-2 border-l-[#E09F3E] bg-[#141415]/60 flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-[#EDEDED]">Incoming claim</span>
                <div className="flex flex-wrap items-center gap-2.5">
                  {renderConflictBadge(activeConflict.conflict_type)}
                  <span className="font-mono text-xs tabular-nums text-[#E09F3E]">
                    {Math.round(activeConflict.similarity_score * 100)}% match
                  </span>
                </div>
              </div>

              {/* Right Pane Body */}
              <div className="p-5 flex-1 space-y-4">
                <div>
                  <h2 className="text-base font-medium text-[#EDEDED] leading-snug">
                    {activeConflict.incoming_record.title}
                  </h2>
                  {activeConflict.incoming_record.source_url && (
                    <a
                      href={activeConflict.incoming_record.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={cn(
                        'inline-flex items-center gap-1.5 mt-1.5 text-xs font-mono text-[#E09F3E] hover:underline rounded',
                        focusRingClass,
                      )}
                    >
                      <span className="truncate max-w-xs">
                        {activeConflict.incoming_record.source_url}
                      </span>
                      <ExternalLink className="w-4 h-4 shrink-0" strokeWidth={1.5} />
                    </a>
                  )}
                </div>

                <div className="text-[13px] leading-[1.5] text-[#A1A1A6] p-3 rounded-lg bg-[#141415] border border-[#EDEDED]/[0.08]">
                  {activeConflict.incoming_record.summary}
                </div>

                <div>
                  <span className="block text-xs font-medium text-[#85858B] mb-2">
                    Incoming content
                  </span>
                  <div className="p-4 rounded-lg bg-[#141415] border border-[#EDEDED]/[0.08] text-[13px] font-mono leading-relaxed text-[#EDEDED] whitespace-pre-wrap">
                    {activeConflict.incoming_record.content}
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Action Bar */}
          <div className="p-4 rounded-xl bg-[#19191B] border border-[#EDEDED]/[0.08]">
            <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3">
              <span className="text-xs text-[#85858B]">
                Choose a resolution strategy for this conflict
              </span>

              <div className="grid grid-cols-2 sm:flex sm:items-center gap-2">
                {/* 1. Overwrite old (secondary destructive) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('OVERWRITE_OLD')}
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-3.5 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'border border-[#E5484D]/35 text-[#E5484D] bg-[#E5484D]/[0.06] hover:bg-[#E5484D]/[0.12]',
                    transitionClass,
                    focusRingClass,
                  )}
                  title="Purge older record and store incoming claim"
                >
                  <Trash2 className="w-4 h-4" strokeWidth={1.5} />
                  <span>Overwrite old</span>
                </button>

                {/* 2. Keep duplicate (secondary neutral) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('STORE_DUPLICATE')}
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-3.5 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'bg-[#232325] hover:bg-[#2C2C2F] border border-[#EDEDED]/[0.08] text-[#EDEDED]',
                    transitionClass,
                    focusRingClass,
                  )}
                  title="Retain both records independently in vector storage"
                >
                  <Copy className="w-4 h-4 text-[#85858B]" strokeWidth={1.5} />
                  <span>Keep duplicate</span>
                </button>

                {/* 3. Discard new (secondary neutral) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('DISCARD_NEW')}
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-3.5 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'bg-[#232325] hover:bg-[#2C2C2F] border border-[#EDEDED]/[0.08] text-[#EDEDED]',
                    transitionClass,
                    focusRingClass,
                  )}
                  title="Reject incoming claim and preserve existing record"
                >
                  <XCircle className="w-4 h-4 text-[#85858B]" strokeWidth={1.5} />
                  <span>Discard new</span>
                </button>

                {/* 4. Merge both (single primary action) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('SYNTHESIZE_MERGE')}
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-4 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'bg-[#E09F3E] text-[#141415] hover:bg-[#E8B15E]',
                    transitionClass,
                    focusRingClass,
                  )}
                  title="Consolidate both claims into a unified entity"
                >
                  <GitMerge className="w-4 h-4" strokeWidth={1.5} />
                  <span>Merge both</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      ) : (
        /* Empty State */
        <div className="mt-12 py-16 px-4 rounded-2xl border border-[#EDEDED]/[0.08] bg-[#19191B] text-center space-y-3">
          <div className="w-12 h-12 mx-auto rounded-xl bg-[#4CC38A]/10 text-[#4CC38A] border border-[#4CC38A]/25 flex items-center justify-center">
            <CheckCircle2 className="w-[18px] h-[18px]" strokeWidth={1.5} />
          </div>
          <h2 className="text-base font-medium text-[#EDEDED]">No pending knowledge conflicts</h2>
          <p className="text-xs text-[#A1A1A6] max-w-md mx-auto leading-relaxed">
            All detected overlaps and contradictions have been reconciled
          </p>
          <div className="pt-2">
            <button
              type="button"
              onClick={handleResetMock}
              className={cn(
                'inline-flex items-center justify-center h-9 px-4 rounded-lg text-xs font-medium cursor-pointer',
                'bg-[#232325] hover:bg-[#2C2C2F] text-[#EDEDED] border border-[#EDEDED]/[0.08]',
                transitionClass,
                focusRingClass,
              )}
            >
              Reload sample conflicts
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
