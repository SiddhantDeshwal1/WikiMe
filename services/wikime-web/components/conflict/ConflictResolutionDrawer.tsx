'use client';

import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertCircle,
  AlertTriangle,
  Calendar,
  CheckCircle2,
  Copy,
  ExternalLink,
  GitMerge,
  Loader2,
  RefreshCw,
  Trash2,
  XCircle,
} from 'lucide-react';
import { toast } from 'sonner';
import { CompletionBurst } from '@/components/motion/CompletionBurst';
import { ApiError, listConflicts, resolveConflict } from '@/lib/apiClient';
import type { ConflictRecordDTO, IngestConflictAction } from '@/lib/dtos';
import { useAuthStore } from '@/stores/authStore';
import { useIngestStore } from '@/stores/ingestStore';
import { cn } from '@/lib/utils';

export interface ConflictResolutionDrawerProps {
  conflicts?: ConflictRecordDTO[];
  onActionComplete?: (conflictId: string, action: IngestConflictAction) => void;
  className?: string;
}

function renderMatchKindBadge(matchKind: string) {
  switch (matchKind) {
    case 'CONTRADICTION':
    case 'FACTUAL_CONTRADICTION':
      return (
        <span className="inline-flex items-center gap-2 text-xs font-sans tabular-nums text-[var(--semantic-negative)]">
          <span
            className="w-1.5 h-1.5 rounded-full shrink-0 bg-[var(--semantic-negative)]"
            aria-hidden="true"
          />
          <span>Contradiction</span>
        </span>
      );
    case 'EXACT_HASH_DUPLICATE':
    case 'EXACT_OVERLAP':
      return (
        <span className="inline-flex items-center gap-2 text-xs font-sans tabular-nums text-[var(--text-secondary)]">
          <span
            className="w-1.5 h-1.5 rounded-full shrink-0 bg-[var(--text-muted)]"
            aria-hidden="true"
          />
          <span>Exact duplicate</span>
        </span>
      );
    case 'HIGH_SIMILARITY':
    case 'HIGH_PARTIAL_OVERLAP':
    default:
      return (
        <span className="inline-flex items-center gap-2 text-xs font-sans tabular-nums text-[var(--text-secondary)]">
          <span
            className="w-1.5 h-1.5 rounded-full shrink-0 bg-[var(--text-muted)]"
            aria-hidden="true"
          />
          <span>High similarity</span>
        </span>
      );
  }
}

function formatDate(iso?: string | null): string {
  if (!iso) return 'Recently';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleDateString(undefined, {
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

function formatNumericSimilarity(score: number): string {
  if (!Number.isFinite(score)) return '0.00';
  const normalized = score > 1 && score <= 100 ? score / 100 : score;
  return normalized.toFixed(2);
}

const ACTION_FEEDBACK: Record<IngestConflictAction, { title: string; description: string }> = {
  REPLACE_EXISTING: {
    title: 'Existing memory replaced',
    description: 'Updated the knowledge index with the incoming version.',
  },
  KEEP_BOTH: {
    title: 'Kept both memories',
    description: 'Both records are preserved independently in your knowledge library.',
  },
  MERGE: {
    title: 'Merged draft created',
    description: 'Combined both memories into a draft ready for final review.',
  },
  DISCARD_NEW: {
    title: 'Incoming upload discarded',
    description: 'Preserved your existing saved memory without changes.',
  },
};

export function ConflictResolutionDrawer({
  conflicts: propConflicts,
  onActionComplete,
  className,
}: ConflictResolutionDrawerProps) {
  const queryClient = useQueryClient();
  const workspaceId = useAuthStore((s) => s.workspaceId);
  const draftsMap = useIngestStore((s) => s.drafts);
  const upsertDraft = useIngestStore((s) => s.upsertDraft);

  const [selectedIndex, setSelectedIndex] = useState(0);
  const [resolvedBurstActive, setResolvedBurstActive] = useState(false);
  const burstTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (burstTimerRef.current !== null) {
        clearTimeout(burstTimerRef.current);
      }
    };
  }, []);

  const conflictsQuery = useQuery({
    queryKey: ['conflicts', workspaceId],
    queryFn: ({ signal }) => listConflicts(signal),
    enabled: propConflicts === undefined,
  });

  const allConflicts = useMemo(() => {
    const raw = propConflicts ?? conflictsQuery.data ?? [];
    return raw.filter((c) => !c.resolution_status || c.resolution_status === 'PENDING');
  }, [conflictsQuery.data, propConflicts]);

  const safeIndex = Math.min(selectedIndex, Math.max(0, allConflicts.length - 1));
  const activeConflict = allConflicts[safeIndex];

  const resolveMutation = useMutation({
    mutationFn: async ({
      conflict,
      action,
    }: {
      conflict: ConflictRecordDTO;
      action: IngestConflictAction;
    }) => {
      const reviewRevision =
        conflict.ingest_id && draftsMap[conflict.ingest_id]
          ? draftsMap[conflict.ingest_id].review_revision
          : undefined;
      return resolveConflict(conflict.conflict_id, {
        action,
        review_revision: reviewRevision,
        ...(conflict.target_scope === 'assertion' || conflict.target_scope === 'memory'
          ? { target_scope: conflict.target_scope }
          : {}),
        ...(conflict.target_assertion_id
          ? { target_assertion_id: conflict.target_assertion_id }
          : {}),
        ...(conflict.incoming_assertion_id
          ? { incoming_assertion_id: conflict.incoming_assertion_id }
          : {}),
      });
    },
    onSuccess: (res, { conflict, action }) => {
      if (res.draft) {
        upsertDraft(res.draft);
      }
      const feedback = ACTION_FEEDBACK[action];
      toast.success(feedback.title, { description: feedback.description });
      if (burstTimerRef.current !== null) {
        clearTimeout(burstTimerRef.current);
      }
      setResolvedBurstActive(true);
      burstTimerRef.current = setTimeout(() => {
        setResolvedBurstActive(false);
        burstTimerRef.current = null;
      }, 650);
      onActionComplete?.(conflict.conflict_id, action);
      void queryClient.invalidateQueries({ queryKey: ['conflicts'] });
      void queryClient.invalidateQueries({ queryKey: ['memories'] });
      void queryClient.invalidateQueries({ queryKey: ['search'] });
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 409) {
        if (err.latestDraft) {
          upsertDraft(err.latestDraft);
        }
        toast.info('Conflict updated before saving. Reloaded the latest state.');
        void queryClient.invalidateQueries({ queryKey: ['conflicts'] });
        return;
      }
      toast.error(err instanceof Error ? err.message : 'Unable to resolve conflict.');
    },
  });

  const transitionClass =
    'transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none';
  const focusRingClass =
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

  const existingTitle =
    activeConflict?.existing_record?.title || activeConflict?.existing_title || 'Existing memory';
  const existingSummary =
    activeConflict?.existing_record?.summary || activeConflict?.existing_summary || '';
  const existingClaims = activeConflict?.existing_claims ?? [];
  const existingExcerpt = activeConflict?.existing_excerpt || '';
  const existingFilename = activeConflict?.existing_filename || '';
  const existingContent = activeConflict?.existing_record?.content || '';
  const existingSourceUrl = activeConflict?.existing_record?.source_url;
  const existingDate =
    activeConflict?.existing_date ||
    activeConflict?.existing_record?.indexed_at ||
    activeConflict?.created_at;

  const incomingDraft = activeConflict?.ingest_id ? draftsMap[activeConflict.ingest_id] : undefined;
  const incomingTitle =
    activeConflict?.incoming_record?.title || incomingDraft?.title || 'Incoming upload';
  const incomingSummary = activeConflict?.incoming_record?.summary || incomingDraft?.summary || '';
  const incomingClaims = activeConflict?.incoming_claims ?? incomingDraft?.claims ?? [];
  const incomingExcerpt = activeConflict?.incoming_excerpt || '';
  const incomingFilename =
    activeConflict?.incoming_filename || incomingDraft?.sources[0]?.original_filename || '';
  const incomingDate =
    activeConflict?.incoming_date || activeConflict?.incoming_record?.submitted_at || '';
  const incomingContent =
    activeConflict?.incoming_record?.content || incomingDraft?.extracted_text_preview || '';
  const incomingSourceUrl = activeConflict?.incoming_record?.source_url;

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
            <h1 className="relative inline-flex items-center text-[28px] leading-[1.15] font-medium tracking-[-0.02em] text-[var(--text-primary)]">
              <CompletionBurst active={resolvedBurstActive} />
              Knowledge conflict reconciliation
            </h1>
            <p className="mt-2 text-sm text-[var(--text-secondary)]">
              Compare colliding claims side by side before updating your index
            </p>
          </div>
        </div>

        {/* Conflicts Selector Tabs */}
        {allConflicts.length > 0 && (
          <div className="flex items-center gap-2 mt-6 overflow-x-auto pb-1">
            <span className="text-xs font-medium text-[var(--text-muted)] mr-1 shrink-0">
              Pending
            </span>
            {allConflicts.map((c, idx) => {
              const isActive = safeIndex === idx;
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
                  <span className="truncate max-w-[180px]">
                    {c.existing_record?.title || c.existing_title || c.match_kind}
                  </span>
                  <span
                    className={cn(
                      'font-sans text-xs tabular-nums',
                      isActive ? 'text-[var(--text-primary)]' : 'text-[var(--text-muted)]',
                    )}
                  >
                    {formatNumericSimilarity(c.similarity_score)}
                  </span>
                </button>
              );
            })}
          </div>
        )}
      </div>

      {propConflicts === undefined && conflictsQuery.isLoading ? (
        <div className="mt-12 py-16 flex flex-col items-center gap-2 text-xs text-[var(--text-muted)]">
          <Loader2 className="w-5 h-5 animate-spin" strokeWidth={2} aria-hidden="true" />
          <span>Loading pending conflicts...</span>
        </div>
      ) : propConflicts === undefined && conflictsQuery.isError ? (
        <div
          role="alert"
          className="mt-8 rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] p-6 space-y-3 text-sm"
        >
          <div className="flex items-start gap-2 text-[var(--semantic-negative-text,#ff8a8d)]">
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" strokeWidth={2} aria-hidden="true" />
            <span>
              {conflictsQuery.error instanceof Error
                ? conflictsQuery.error.message
                : 'Unable to load pending conflicts.'}
            </span>
          </div>
          <button
            type="button"
            onClick={() => void conflictsQuery.refetch()}
            className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--text-primary)] cursor-pointer"
          >
            <RefreshCw className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
            <span>Retry</span>
          </button>
        </div>
      ) : activeConflict ? (
        <div className="mt-6 space-y-6">
          {/* Reason Banner */}
          <div className="rounded-xl bg-[var(--bg-card)] border border-[var(--border-hairline)] px-4 py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2 text-xs">
            <div className="flex items-start sm:items-center gap-2 text-[var(--text-primary)]">
              <AlertTriangle
                className="w-4 h-4 shrink-0 text-[var(--text-secondary)]"
                strokeWidth={2}
              />
              <span className="leading-5">
                {activeConflict.reason || 'Potential overlap or contradiction detected.'}
              </span>
              {activeConflict.target_scope && (
                <span
                  data-testid="conflict-target-scope"
                  className="inline-flex items-center rounded-full border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-2 py-0.5 text-[11px] font-medium text-[var(--text-secondary)] shrink-0"
                >
                  Scope: {activeConflict.target_scope}
                </span>
              )}
            </div>
            <span className="font-sans text-xs text-[var(--text-muted)] tabular-nums shrink-0">
              Detected {formatDate(activeConflict.created_at)}
            </span>
          </div>

          {/* Structured Claim Pairs (when available from AI analysis) */}
          {activeConflict.claim_pairs && activeConflict.claim_pairs.length > 0 && (
            <div className="rounded-xl bg-[var(--bg-card)] border border-[var(--border-hairline)] p-4 space-y-3">
              <h2 className="text-xs font-medium text-[var(--text-secondary)]">
                Claim-by-claim comparison
              </h2>
              <div className="space-y-2.5">
                {activeConflict.claim_pairs.map((pair, idx) => (
                  <div
                    key={idx}
                    className="rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-page)] p-3 space-y-2 text-xs"
                  >
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                      <div className="space-y-1">
                        <span className="block text-[11px] font-medium text-[var(--text-muted)]">
                          Existing claim
                        </span>
                        <p className="text-[var(--text-primary)]">{pair.existing_claim || '—'}</p>
                        {pair.existing_excerpt && (
                          <blockquote className="rounded border border-[var(--border-hairline)] bg-[var(--bg-card)] p-2 text-[11px] text-[var(--text-secondary)] whitespace-pre-wrap">
                            {pair.existing_excerpt}
                          </blockquote>
                        )}
                        {(pair.existing_filename || pair.existing_date) && (
                          <p className="text-[10px] font-sans tabular-nums text-[var(--text-muted)]">
                            {[
                              pair.existing_filename,
                              pair.existing_date ? formatDate(pair.existing_date) : null,
                            ]
                              .filter(Boolean)
                              .join(' · ')}
                          </p>
                        )}
                      </div>
                      <div className="space-y-1">
                        <span className="block text-[11px] font-medium text-[var(--text-muted)]">
                          Incoming claim
                        </span>
                        <p className="text-[var(--text-primary)]">{pair.incoming_claim || '—'}</p>
                        {pair.incoming_excerpt && (
                          <blockquote className="rounded border border-[var(--border-hairline)] bg-[var(--bg-card)] p-2 text-[11px] text-[var(--text-secondary)] whitespace-pre-wrap">
                            {pair.incoming_excerpt}
                          </blockquote>
                        )}
                        {(pair.incoming_filename || pair.incoming_date) && (
                          <p className="text-[10px] font-sans tabular-nums text-[var(--text-muted)]">
                            {[
                              pair.incoming_filename,
                              pair.incoming_date ? formatDate(pair.incoming_date) : null,
                            ]
                              .filter(Boolean)
                              .join(' · ')}
                          </p>
                        )}
                      </div>
                    </div>
                    {(pair.relationship || pair.explanation) && (
                      <div className="pt-2 border-t border-[var(--border-hairline)] text-[var(--text-secondary)] flex flex-wrap gap-2">
                        {pair.relationship && (
                          <span className="font-sans tabular-nums text-[11px] text-[var(--accent-ring)]">
                            {pair.relationship}
                          </span>
                        )}
                        {pair.explanation && <span>{pair.explanation}</span>}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Side-by-Side Comparison Container */}
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
            {/* Left Pane: Existing Memory */}
            <div className="flex flex-col rounded-xl bg-[var(--bg-card)] border border-[var(--border-hairline)] overflow-hidden">
              <div className="px-5 py-3 border-b border-[var(--border-hairline)] bg-[var(--bg-rail)] flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-[var(--text-secondary)]">
                  Existing memory
                </span>
                <div className="flex items-center gap-2 text-xs font-sans text-[var(--text-muted)] tabular-nums">
                  {existingFilename && (
                    <span className="truncate max-w-[160px]">{existingFilename}</span>
                  )}
                  <Calendar className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={2} />
                  <span>{formatDate(existingDate)}</span>
                </div>
              </div>

              <div className="p-5 flex-1 space-y-4">
                <div>
                  <h2 className="text-base font-medium text-[var(--text-primary)] leading-snug">
                    {existingTitle}
                  </h2>
                  {existingSourceUrl && (
                    <a
                      href={existingSourceUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={cn(
                        'inline-flex items-center gap-2 mt-1 text-xs font-sans tabular-nums text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:underline underline-offset-4 rounded',
                        transitionClass,
                        focusRingClass,
                      )}
                    >
                      <span className="truncate max-w-xs">{existingSourceUrl}</span>
                      <ExternalLink className="w-4 h-4 shrink-0" strokeWidth={2} />
                    </a>
                  )}
                </div>

                {existingSummary && (
                  <div className="text-[13px] leading-5 text-[var(--text-secondary)] p-3 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)]">
                    {existingSummary}
                  </div>
                )}

                {existingClaims.length > 0 && (
                  <div>
                    <span className="block text-xs font-medium text-[var(--text-muted)] mb-2">
                      Existing claims
                    </span>
                    <ul className="p-4 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)] text-[13px] leading-5 text-[var(--text-primary)] list-disc pl-7 space-y-1">
                      {existingClaims.map((claim, idx) => (
                        <li key={idx}>{claim}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {existingExcerpt && (
                  <div>
                    <span className="block text-xs font-medium text-[var(--text-muted)] mb-2">
                      Excerpt
                    </span>
                    <blockquote className="p-3 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)] text-[13px] font-sans leading-5 text-[var(--text-secondary)] whitespace-pre-wrap">
                      {existingExcerpt}
                    </blockquote>
                  </div>
                )}

                {existingContent && (
                  <div>
                    <span className="block text-xs font-medium text-[var(--text-muted)] mb-2">
                      Stored content
                    </span>
                    <div className="p-4 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)] text-[13px] font-sans leading-5 text-[var(--text-primary)] whitespace-pre-wrap">
                      {existingContent}
                    </div>
                  </div>
                )}
              </div>
            </div>

            {/* Right Pane: Incoming Upload */}
            <div className="flex flex-col rounded-xl bg-[var(--bg-card)] border border-[var(--border-hairline)] overflow-hidden">
              <div className="px-5 py-3 border-b border-[var(--border-hairline)] border-l-2 border-l-[var(--accent)] bg-[var(--bg-rail)] flex flex-wrap items-center justify-between gap-2">
                <span className="text-xs font-medium text-[var(--text-primary)]">
                  Incoming claim
                </span>
                <div className="flex flex-wrap items-center gap-3">
                  {incomingFilename && (
                    <span className="text-xs font-sans text-[var(--text-muted)] truncate max-w-[160px]">
                      {incomingFilename}
                    </span>
                  )}
                  {incomingDate && (
                    <span className="text-xs font-sans tabular-nums text-[var(--text-muted)]">
                      {formatDate(incomingDate)}
                    </span>
                  )}
                  {renderMatchKindBadge(activeConflict.match_kind)}
                  <span className="font-sans text-xs tabular-nums text-[var(--text-secondary)]">
                    {formatNumericSimilarity(activeConflict.similarity_score)} similarity
                  </span>
                </div>
              </div>

              <div className="p-5 flex-1 space-y-4">
                <div>
                  <h2 className="text-base font-medium text-[var(--text-primary)] leading-snug">
                    {incomingTitle}
                  </h2>
                  {incomingSourceUrl && (
                    <a
                      href={incomingSourceUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={cn(
                        'inline-flex items-center gap-2 mt-1 text-xs font-sans tabular-nums text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:underline underline-offset-4 rounded',
                        transitionClass,
                        focusRingClass,
                      )}
                    >
                      <span className="truncate max-w-xs">{incomingSourceUrl}</span>
                      <ExternalLink className="w-4 h-4 shrink-0" strokeWidth={2} />
                    </a>
                  )}
                </div>

                {incomingSummary && (
                  <div className="text-[13px] leading-5 text-[var(--text-secondary)] p-3 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)]">
                    {incomingSummary}
                  </div>
                )}

                {incomingClaims.length > 0 && (
                  <div>
                    <span className="block text-xs font-medium text-[var(--text-muted)] mb-2">
                      Incoming claims
                    </span>
                    <ul className="p-4 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)] text-[13px] leading-5 text-[var(--text-primary)] list-disc pl-7 space-y-1">
                      {incomingClaims.map((claim, idx) => (
                        <li key={idx}>{claim}</li>
                      ))}
                    </ul>
                  </div>
                )}

                {incomingExcerpt && (
                  <div>
                    <span className="block text-xs font-medium text-[var(--text-muted)] mb-2">
                      Excerpt
                    </span>
                    <blockquote className="p-3 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)] text-[13px] font-sans leading-5 text-[var(--text-secondary)] whitespace-pre-wrap">
                      {incomingExcerpt}
                    </blockquote>
                  </div>
                )}

                {incomingContent && (
                  <div>
                    <span className="block text-xs font-medium text-[var(--text-muted)] mb-2">
                      Incoming content
                    </span>
                    <div className="p-4 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)] text-[13px] font-sans leading-5 text-[var(--text-primary)] whitespace-pre-wrap">
                      {incomingContent}
                    </div>
                  </div>
                )}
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
                <button
                  type="button"
                  disabled={resolveMutation.isPending}
                  onClick={() =>
                    resolveMutation.mutate({
                      conflict: activeConflict,
                      action: 'REPLACE_EXISTING',
                    })
                  }
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-3 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'border border-[var(--semantic-negative-border)] text-[var(--semantic-negative-text)] bg-[var(--semantic-negative-soft)] hover:bg-[var(--semantic-negative)]/20',
                    transitionClass,
                    focusRingClass,
                  )}
                >
                  <Trash2 className="w-4 h-4" strokeWidth={2} />
                  <span>Replace existing</span>
                </button>

                <button
                  type="button"
                  disabled={resolveMutation.isPending}
                  onClick={() =>
                    resolveMutation.mutate({
                      conflict: activeConflict,
                      action: 'KEEP_BOTH',
                    })
                  }
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-3 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)] text-[var(--text-primary)]',
                    transitionClass,
                    focusRingClass,
                  )}
                >
                  <Copy className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={2} />
                  <span>Keep both</span>
                </button>

                <button
                  type="button"
                  disabled={resolveMutation.isPending}
                  onClick={() =>
                    resolveMutation.mutate({
                      conflict: activeConflict,
                      action: 'DISCARD_NEW',
                    })
                  }
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-3 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)] text-[var(--text-primary)]',
                    transitionClass,
                    focusRingClass,
                  )}
                >
                  <XCircle className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={2} />
                  <span>Discard new</span>
                </button>

                <button
                  type="button"
                  disabled={resolveMutation.isPending}
                  onClick={() =>
                    resolveMutation.mutate({
                      conflict: activeConflict,
                      action: 'MERGE',
                    })
                  }
                  className={cn(
                    'inline-flex items-center justify-center gap-2 rounded-lg h-9 px-4 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed',
                    'bg-[var(--btn-primary-bg)] hover:bg-[var(--btn-primary-hover)] text-[var(--btn-primary-ink)] shadow-[inset_0_1px_0_rgba(255,255,255,0.22)]',
                    transitionClass,
                    focusRingClass,
                  )}
                >
                  <GitMerge className="w-4 h-4" strokeWidth={2} />
                  <span>Merge</span>
                </button>
              </div>
            </div>
          </div>
        </div>
      ) : (
        /* Honest Empty State */
        <div className="wm-empty-enter mt-12 py-16 px-4 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] text-center space-y-3">
          <div className="w-12 h-12 mx-auto rounded-lg bg-[var(--semantic-positive-soft)] text-[var(--semantic-positive)] border border-[var(--semantic-positive-border)] flex items-center justify-center">
            <CheckCircle2 className="w-4 h-4" strokeWidth={2} />
          </div>
          <h2 className="text-base font-medium text-[var(--text-primary)]">
            No pending knowledge conflicts
          </h2>
          <p className="text-xs text-[var(--text-secondary)] max-w-md mx-auto leading-5">
            New overlaps or contradictions discovered during upload review will appear here.
          </p>
        </div>
      )}
    </div>
  );
}

export default ConflictResolutionDrawer;
