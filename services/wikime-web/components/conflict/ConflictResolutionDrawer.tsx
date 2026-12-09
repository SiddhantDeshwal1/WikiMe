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
        <span className="inline-flex items-center gap-2 text-xs font-mono text-[var(--text-secondary)]">
          <span
            className="w-1.5 h-1.5 rounded-full shrink-0 bg-[var(--text-muted)]"
            aria-hidden="true"
          />
          <span>Partial overlap</span>
        </span>
      );
    case 'FACTUAL_CONTRADICTION':
      return (
        <span className="inline-flex items-center gap-2 text-xs font-mono text-[var(--semantic-negative)]">
          <span
            className="w-1.5 h-1.5 rounded-full shrink-0 bg-[var(--semantic-negative)]"
            aria-hidden="true"
          />
          <span>Contradiction</span>
        </span>
      );
    case 'EXACT_OVERLAP':
    default:
      return (
        <span className="inline-flex items-center gap-2 text-xs font-mono text-[var(--text-secondary)]">
          <span
            className="w-1.5 h-1.5 rounded-full shrink-0 bg-[var(--text-muted)]"
            aria-hidden="true"
          />
          <span>Exact overlap</span>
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
    'transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none';
  const focusRingClass =
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

  return (
    <div
      className={cn(
        'min-h-full bg-[var(--bg-page)] text-[var(--text-primary)] pt-6 md:pt-12 pb-12 px-4 sm:px-8 max-w-7xl mx-auto',
        className,
      )}
    >
      {/* Header */}
      <div className="pb-6 border-b border-[var(--border-hairline)]">
        <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4">
          <div>
            <h1 className="text-[28px] leading-[1.15] font-medium tracking-[-0.02em] text-[var(--text-primary)]">
              Knowledge conflict reconciliation
            </h1>
            <p className="mt-2 text-sm text-[var(--text-secondary)]">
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
                'bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] text-[var(--text-primary)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)]',
                transitionClass,
                focusRingClass,
              )}
            >
              <RefreshCw className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
              <span>Reset conflicts ({INITIAL_MOCK_CONFLICTS.length})</span>
            </button>
          )}
        </div>

        {/* Conflicts Selector Tabs if multiple */}
        {conflicts.length > 0 && (
          <div className="flex items-center gap-2 mt-6 overflow-x-auto pb-1">
            <span className="text-xs font-medium text-[var(--text-muted)] mr-1 shrink-0">
              Pending
            </span>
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
                      ? 'bg-[var(--bg-raised)] text-[var(--text-primary)] border-[var(--border-strong)] border-l-2 border-l-[var(--accent)]'
                      : 'bg-[var(--bg-card)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] border-[var(--border-hairline)] hover:border-[var(--border-strong)]',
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
                      isActive ? 'text-[var(--text-primary)]' : 'text-[var(--text-muted)]',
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
          <div className="rounded-xl bg-[var(--bg-card)] border border-[var(--border-hairline)] px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
            <div className="flex items-start sm:items-center gap-2 text-[var(--text-primary)]">
              <AlertTriangle
                className="w-4 h-4 shrink-0 text-[var(--text-secondary)]"
                strokeWidth={1.5}
              />
              <span className="leading-5">{activeConflict.reason}</span>
            </div>
            <span className="font-mono text-xs text-[var(--text-muted)] tabular-nums shrink-0">
              Detected {formatDate(activeConflict.detected_at)}
            </span>
          </div>

          {/* Side-by-Side Comparison Container */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Left Pane: Existing Memory */}
            <div className="flex flex-col rounded-xl bg-[var(--bg-card)] border border-[var(--border-hairline)] overflow-hidden">
              {/* Left Pane Header */}
              <div className="px-5 py-3 border-b border-[var(--border-hairline)] bg-[var(--bg-rail)] flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-[var(--text-secondary)]">
                  Existing memory
                </span>
                <div className="flex items-center gap-2 text-xs font-mono text-[var(--text-muted)] tabular-nums">
                  <Calendar className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
                  <span>Indexed {formatDate(activeConflict.existing_record.indexed_at)}</span>
                </div>
              </div>

              {/* Left Pane Body */}
              <div className="p-5 flex-1 space-y-4">
                <div>
                  <h2 className="text-base font-medium text-[var(--text-primary)] leading-snug">
                    {activeConflict.existing_record.title}
                  </h2>
                  {activeConflict.existing_record.source_url && (
                    <a
                      href={activeConflict.existing_record.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={cn(
                        'inline-flex items-center gap-2 mt-1 text-xs font-mono text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:underline underline-offset-4 rounded',
                        'transition-[color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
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

                <div className="text-[13px] leading-5 text-[var(--text-secondary)] p-3 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)]">
                  {activeConflict.existing_record.summary}
                </div>

                <div>
                  <span className="block text-xs font-medium text-[var(--text-muted)] mb-2">
                    Stored content
                  </span>
                  <div className="p-4 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)] text-[13px] font-mono leading-5 text-[var(--text-primary)] whitespace-pre-wrap">
                    {activeConflict.existing_record.content}
                  </div>
                </div>
              </div>
            </div>

            {/* Right Pane: Incoming Claim */}
            <div className="flex flex-col rounded-xl bg-[var(--bg-card)] border border-[var(--border-hairline)] overflow-hidden">
              {/* Right Pane Header */}
              <div className="px-5 py-3 border-b border-[var(--border-hairline)] border-l-2 border-l-[var(--accent)] bg-[var(--bg-rail)] flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-[var(--text-primary)]">
                  Incoming claim
                </span>
                <div className="flex flex-wrap items-center gap-3">
                  {renderConflictBadge(activeConflict.conflict_type)}
                  <span className="font-mono text-xs tabular-nums text-[var(--text-secondary)]">
                    {Math.round(activeConflict.similarity_score * 100)}% match
                  </span>
                </div>
              </div>

              {/* Right Pane Body */}
              <div className="p-5 flex-1 space-y-4">
                <div>
                  <h2 className="text-base font-medium text-[var(--text-primary)] leading-snug">
                    {activeConflict.incoming_record.title}
                  </h2>
                  {activeConflict.incoming_record.source_url && (
                    <a
                      href={activeConflict.incoming_record.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={cn(
                        'inline-flex items-center gap-2 mt-1 text-xs font-mono text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:underline underline-offset-4 rounded',
                        'transition-[color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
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

                <div className="text-[13px] leading-5 text-[var(--text-secondary)] p-3 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)]">
                  {activeConflict.incoming_record.summary}
                </div>

                <div>
                  <span className="block text-xs font-medium text-[var(--text-muted)] mb-2">
                    Incoming content
                  </span>
                  <div className="p-4 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)] text-[13px] font-mono leading-5 text-[var(--text-primary)] whitespace-pre-wrap">
                    {activeConflict.incoming_record.content}
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* Action Bar */}
          <div className="p-4 rounded-xl bg-[var(--bg-card)] border border-[var(--border-hairline)]">
            <div className="flex flex-col sm:flex-row items-stretch sm:items-center justify-between gap-3">
              <span className="text-xs text-[var(--text-muted)]">
                Choose a resolution strategy for this conflict
              </span>

              <div className="grid grid-cols-2 sm:flex sm:items-center gap-2">
                {/* 1. Overwrite old (secondary destructive) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('OVERWRITE_OLD')}
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-3 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'border border-[var(--semantic-negative-border)] text-[var(--semantic-negative-text)] bg-[var(--semantic-negative-soft)] hover:bg-[var(--semantic-negative)]/20',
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
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-3 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)] text-[var(--text-primary)]',
                    transitionClass,
                    focusRingClass,
                  )}
                  title="Retain both records independently in vector storage"
                >
                  <Copy className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
                  <span>Keep duplicate</span>
                </button>

                {/* 3. Discard new (secondary neutral) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('DISCARD_NEW')}
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-3 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)] text-[var(--text-primary)]',
                    transitionClass,
                    focusRingClass,
                  )}
                  title="Reject incoming claim and preserve existing record"
                >
                  <XCircle className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
                  <span>Discard new</span>
                </button>

                {/* 4. Merge both (single primary action) */}
                <button
                  type="button"
                  disabled={isProcessing}
                  onClick={() => handleResolve('SYNTHESIZE_MERGE')}
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-4 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'bg-[var(--btn-primary-bg)] hover:bg-[var(--btn-primary-hover)] text-[var(--btn-primary-ink)] shadow-[inset_0_1px_0_rgba(255,255,255,0.22)]',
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
        <div className="mt-12 py-16 px-4 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] text-center space-y-3">
          <div className="w-12 h-12 mx-auto rounded-lg bg-[var(--semantic-positive-soft)] text-[var(--semantic-positive)] border border-[var(--semantic-positive-border)] flex items-center justify-center">
            <CheckCircle2 className="w-4 h-4" strokeWidth={1.5} />
          </div>
          <h2 className="text-base font-medium text-[var(--text-primary)]">
            No pending knowledge conflicts
          </h2>
          <p className="text-xs text-[var(--text-secondary)] max-w-md mx-auto leading-5">
            All detected overlaps and contradictions have been reconciled
          </p>
          <div className="pt-2">
            <button
              type="button"
              onClick={handleResetMock}
              className={cn(
                'inline-flex items-center justify-center h-9 px-4 rounded-lg text-xs font-medium cursor-pointer',
                'bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] text-[var(--text-primary)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)]',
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
