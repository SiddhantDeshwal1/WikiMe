'use client';

import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  FileText,
  GitMerge,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Trash2,
} from 'lucide-react';
import { CompletionBurst } from '@/components/motion/CompletionBurst';
import { ApiError } from '@/lib/apiClient';
import { useIngest } from '@/hooks/useIngest';
import type {
  ConfirmIngestResolutionDTO,
  IngestConflictAction,
  IngestConflictDTO,
  IngestDraftDTO,
  IngestSourceDTO,
  IngestStatus,
} from '@/lib/dtos';
import { POLLABLE_INGEST_STATUSES, useIngestStore } from '@/stores/ingestStore';
import { cn } from '@/lib/utils';

const STATUS_PROGRESSION: readonly IngestStatus[] = [
  'QUEUED',
  'EXTRACTING',
  'ANALYZING',
  'AWAITING_REVIEW',
  'INDEXING',
  'INDEXED',
];

const STATUS_LABELS: Record<IngestStatus, string> = {
  QUEUED: 'Queued',
  EXTRACTING: 'Extracting',
  ANALYZING: 'Analyzing',
  AWAITING_REVIEW: 'Awaiting review',
  INDEXING: 'Indexing',
  INDEXED: 'Indexed',
  DISCARDED: 'Discarded',
  FAILED: 'Failed',
};

const CONFLICT_BUTTONS: { action: IngestConflictAction; label: string }[] = [
  { action: 'KEEP_BOTH', label: 'Keep both' },
  { action: 'REPLACE_EXISTING', label: 'Replace existing' },
  { action: 'MERGE', label: 'Merge' },
  { action: 'DISCARD_NEW', label: 'Discard new' },
];

function isMandatoryPendingConflict(conflict: IngestConflictDTO): boolean {
  if (conflict.resolution_status !== 'PENDING') {
    return false;
  }
  return (
    conflict.requires_resolution ||
    conflict.similarity_score >= 0.9 ||
    conflict.match_kind === 'EXACT_HASH_DUPLICATE'
  );
}

function formatMatchKind(matchKind: string): string {
  switch (matchKind) {
    case 'EXACT_HASH_DUPLICATE':
      return 'Exact hash duplicate';
    case 'CONTRADICTION':
      return 'Potential contradiction';
    case 'HIGH_SIMILARITY':
      return 'High similarity';
    default:
      return matchKind.replace(/_/g, ' ').toLowerCase();
  }
}

function getSourceFileTypeBadge(src: IngestSourceDTO): string {
  if (src.source_kind === 'pasted_text' && !src.original_filename) {
    return 'NOTE';
  }
  const filename = src.original_filename?.trim();
  if (filename) {
    const dotIndex = filename.lastIndexOf('.');
    if (dotIndex > 0 && dotIndex < filename.length - 1) {
      const ext = filename.slice(dotIndex + 1).toLowerCase();
      if (ext === 'pdf') return 'PDF';
      if (ext === 'docx' || ext === 'doc') return 'DOCX';
      if (ext === 'md' || ext === 'markdown') return 'MD';
      if (ext === 'txt' || ext === 'text') return 'TXT';
      if (/^[a-z0-9]{1,6}$/.test(ext)) return ext.toUpperCase();
    }
  }
  const mime = (src.detected_mime || src.declared_mime || '').toLowerCase();
  if (mime.includes('pdf')) return 'PDF';
  if (mime.includes('wordprocessingml') || mime.includes('msword')) return 'DOCX';
  if (mime.includes('markdown')) return 'MD';
  if (mime.includes('text/plain')) return 'TXT';
  return src.source_kind === 'pasted_text' ? 'NOTE' : 'FILE';
}

export interface IngestReviewCardProps {
  draft: IngestDraftDTO;
  className?: string;
}

export function IngestReviewCard({ draft: propDraft, className }: IngestReviewCardProps) {
  const upsertDraft = useIngestStore((s) => s.upsertDraft);
  const storedDraft = useIngestStore((s) => s.drafts[propDraft.ingest_id]);
  const draft = storedDraft ?? propDraft;

  const { patchDraft, confirmDraft, resolveConflict, discardDraft, retryDraft } = useIngest({
    autoHydrate: false,
  });

  // Sync externally passed draft into ingestStore so 2s polling and mutations share one source of truth.
  useEffect(() => {
    if (
      !storedDraft ||
      propDraft.review_revision > storedDraft.review_revision ||
      propDraft.updated_at !== storedDraft.updated_at
    ) {
      upsertDraft(propDraft);
    }
  }, [propDraft, storedDraft, upsertDraft]);

  const [titleInput, setTitleInput] = useState(draft.title ?? '');
  const [summaryInput, setSummaryInput] = useState(draft.summary ?? '');
  const [selectedResolutions, setSelectedResolutions] = useState<
    Record<string, IngestConflictAction>
  >({});
  const [actionBusy, setActionBusy] = useState(false);
  const [conflictRefreshNotice, setConflictRefreshNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  useEffect(() => {
    setTitleInput(draft.title ?? '');
    setSummaryInput(draft.summary ?? '');
    setSelectedResolutions({});
  }, [draft.ingest_id, draft.review_revision, draft.title, draft.summary]);

  const pendingConflicts = useMemo(
    () => draft.conflicts.filter(isMandatoryPendingConflict),
    [draft.conflicts],
  );

  const allConflictsResolved = pendingConflicts.every(
    (conflict) => selectedResolutions[conflict.conflict_id] !== undefined,
  );

  const isProcessing = POLLABLE_INGEST_STATUSES.has(draft.status);
  const isAwaitingReview = draft.status === 'AWAITING_REVIEW';
  const isIndexed = draft.status === 'INDEXED';
  const isFailed = draft.status === 'FAILED';
  const isDiscarded = draft.status === 'DISCARDED';

  const currentStepIndex = STATUS_PROGRESSION.indexOf(draft.status);
  const progressPercent = isIndexed
    ? 100
    : currentStepIndex <= 0
      ? 0
      : Math.min(100, (currentStepIndex / (STATUS_PROGRESSION.length - 1)) * 100);

  const handleActionError = (err: unknown, fallback: string) => {
    if (err instanceof ApiError && err.status === 409) {
      setConflictRefreshNotice(
        'This draft changed before saving. Loaded the latest version—please review and confirm.',
      );
      setActionError(null);
      return;
    }
    setActionError(err instanceof Error ? err.message : fallback);
  };

  const handleSaveMetadata = async () => {
    if (actionBusy || !isAwaitingReview) return;
    setActionBusy(true);
    setActionError(null);
    setConflictRefreshNotice(null);
    try {
      await patchDraft(draft.ingest_id, {
        review_revision: draft.review_revision,
        title: titleInput.trim() || undefined,
        summary: summaryInput.trim() || undefined,
      });
    } catch (err) {
      handleActionError(err, 'Unable to save draft edits.');
    } finally {
      setActionBusy(false);
    }
  };

  const handleMergeClick = async (conflict: IngestConflictDTO) => {
    if (actionBusy || !isAwaitingReview) return;
    setActionBusy(true);
    setActionError(null);
    setConflictRefreshNotice(null);
    try {
      await resolveConflict(conflict.conflict_id, draft.ingest_id, 'MERGE', draft.review_revision);
    } catch (err) {
      handleActionError(err, 'Unable to generate merged draft.');
    } finally {
      setActionBusy(false);
    }
  };

  const handleSelectResolution = (conflict: IngestConflictDTO, action: IngestConflictAction) => {
    if (action === 'MERGE') {
      void handleMergeClick(conflict);
      return;
    }
    setSelectedResolutions((prev) => ({
      ...prev,
      [conflict.conflict_id]: action,
    }));
  };

  const handleConfirm = async () => {
    if (actionBusy || !isAwaitingReview || !allConflictsResolved) return;
    setActionBusy(true);
    setActionError(null);
    setConflictRefreshNotice(null);
    try {
      const resolutions: ConfirmIngestResolutionDTO[] = pendingConflicts.map((conflict) => ({
        conflict_id: conflict.conflict_id,
        action: selectedResolutions[conflict.conflict_id],
      }));
      await confirmDraft(draft.ingest_id, {
        review_revision: draft.review_revision,
        title: titleInput.trim() || undefined,
        summary: summaryInput.trim() || undefined,
        resolutions: resolutions.length > 0 ? resolutions : undefined,
      });
    } catch (err) {
      handleActionError(err, 'Unable to confirm upload.');
    } finally {
      setActionBusy(false);
    }
  };

  const handleDiscard = async () => {
    if (actionBusy) return;
    setActionBusy(true);
    setActionError(null);
    try {
      await discardDraft(draft.ingest_id, draft.review_revision);
    } catch (err) {
      handleActionError(err, 'Unable to discard draft.');
    } finally {
      setActionBusy(false);
    }
  };

  const handleRetry = async () => {
    if (actionBusy) return;
    setActionBusy(true);
    setActionError(null);
    try {
      await retryDraft(draft.ingest_id);
    } catch (err) {
      handleActionError(err, 'Unable to retry upload.');
    } finally {
      setActionBusy(false);
    }
  };

  return (
    <section
      aria-label={`Upload review ${draft.title || draft.ingest_id}`}
      data-ingest-id={draft.ingest_id}
      data-status={draft.status}
      className={cn(
        'w-full max-w-[720px] mx-auto rounded-2xl border border-[var(--gx-border)] bg-[var(--bg-card,#19191B)] p-4 text-sm text-[var(--text-primary,#EDEDED)] space-y-4',
        className,
      )}
    >
      {/* Header + Status Badge */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 min-w-0">
          {isProcessing && (
            <Loader2
              className="w-4 h-4 animate-spin text-[var(--accent-ring,#7CA6F8)] shrink-0"
              strokeWidth={2}
              aria-hidden="true"
            />
          )}
          {isIndexed && (
            <CheckCircle2
              className="w-4 h-4 text-[var(--semantic-positive,#4CC38A)] shrink-0"
              strokeWidth={2}
              aria-hidden="true"
            />
          )}
          <span className="font-medium truncate">
            {draft.title || draft.sources[0]?.original_filename || 'Knowledge upload'}
          </span>
          <span className="text-xs font-sans tabular-nums text-[var(--text-muted,#85858B)]">
            rev {draft.review_revision}
          </span>
        </div>

        <div className="flex items-center gap-2">
          {isIndexed ? (
            <span className="relative inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-xs font-medium bg-[rgba(76,195,138,0.14)] text-[var(--semantic-positive,#4CC38A)] border border-[rgba(76,195,138,0.3)]">
              <CompletionBurst active={isIndexed} />
              Saved and searchable
            </span>
          ) : (
            <span className="inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium bg-[var(--bg-raised,#232325)] text-[var(--text-secondary,#A1A1A6)] border border-[var(--border-hairline,rgba(237,237,237,0.08))]">
              {STATUS_LABELS[draft.status]}
            </span>
          )}
        </div>
      </div>

      {/* Status Progression Steps */}
      {!isDiscarded && (
        <div className="relative">
          {/* Continuous horizontal progress track behind step nodes */}
          <div
            aria-hidden="true"
            className="pointer-events-none absolute top-[14px] left-[calc(100%/12)] right-[calc(100%/12)] hidden sm:block h-[2px] rounded-full bg-[var(--border-hairline,rgba(237,237,237,0.12))]"
          >
            <div
              data-testid="ingestion-progress-track"
              data-progress-percent={progressPercent}
              style={{ width: `${progressPercent}%` }}
              className="h-full rounded-full bg-[var(--semantic-positive,#4CC38A)] transition-[width] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none"
            />
          </div>

          <ol
            aria-label="Ingestion progress"
            className="relative z-10 grid grid-cols-3 sm:grid-cols-6 gap-1.5 text-[11px]"
          >
            {STATUS_PROGRESSION.map((step, index) => {
              const isComplete = currentStepIndex > index || isIndexed;
              const isCurrent = draft.status === step && !isIndexed;
              return (
                <li
                  key={step}
                  aria-current={isCurrent ? 'step' : undefined}
                  className={cn(
                    'flex flex-col items-center gap-1 rounded-lg px-2 py-1.5 text-center border bg-[var(--bg-card,#19191B)]/80',
                    isComplete
                      ? 'border-[rgba(76,195,138,0.35)] bg-[rgba(76,195,138,0.08)] text-[var(--semantic-positive,#4CC38A)]'
                      : isCurrent
                        ? 'border-[var(--accent,#4B83F2)] bg-[rgba(75,131,242,0.14)] text-[var(--text-primary,#EDEDED)] font-medium'
                        : 'border-[var(--border-hairline,rgba(237,237,237,0.08))] text-[var(--text-muted,#85858B)]',
                  )}
                >
                  <span
                    aria-hidden="true"
                    className={cn(
                      'flex h-4 w-4 items-center justify-center rounded-full border bg-[var(--bg-card,#19191B)] transition-colors duration-200 motion-reduce:transition-none',
                      isComplete
                        ? 'border-[rgba(76,195,138,0.6)] bg-[rgba(76,195,138,0.18)] text-[var(--semantic-positive,#4CC38A)]'
                        : isCurrent
                          ? 'border-[var(--accent,#4B83F2)] bg-[rgba(75,131,242,0.2)]'
                          : 'border-[var(--border-hairline,rgba(237,237,237,0.16))]',
                    )}
                  >
                    {isComplete ? (
                      <Check className="w-2.5 h-2.5" strokeWidth={2.5} />
                    ) : (
                      <span
                        className={cn(
                          'w-2 h-2 rounded-full',
                          isCurrent
                            ? 'bg-[var(--accent-ring,#7CA6F8)]'
                            : 'bg-[var(--text-muted,#85858B)]/50',
                        )}
                      />
                    )}
                  </span>
                  <span className="w-full truncate">{STATUS_LABELS[step]}</span>
                </li>
              );
            })}
          </ol>
        </div>
      )}

      {/* Conflict Refresh / Action Notices */}
      {conflictRefreshNotice && (
        <div
          role="alert"
          className="rounded-xl border border-[rgba(124,166,248,0.4)] bg-[rgba(75,131,242,0.12)] px-3 py-2 text-xs text-[var(--text-primary,#EDEDED)]"
        >
          {conflictRefreshNotice}
        </div>
      )}

      {actionError && (
        <div
          role="alert"
          className="rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.12)] px-3 py-2 text-xs text-[var(--semantic-negative,#E5484D)]"
        >
          {actionError}
        </div>
      )}

      {/* Processing notice */}
      {isProcessing && (
        <p className="text-xs text-[var(--text-secondary,#A1A1A6)]">
          Upload received—processing. Checking status every 2 seconds while this tab is active.
        </p>
      )}

      {/* Failure banner + Retry */}
      {isFailed && (
        <div className="rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] p-3 space-y-2">
          <p className="text-xs font-medium text-[var(--semantic-negative,#E5484D)]">
            {draft.failure?.message || 'Upload processing failed.'}
          </p>
          <div className="flex flex-wrap items-center gap-2">
            {draft.failure?.retryable && (
              <button
                type="button"
                onClick={() => void handleRetry()}
                disabled={actionBusy}
                className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium bg-[var(--btn-primary-bg,#EDEDED)] text-[var(--btn-primary-ink,#141415)] cursor-pointer disabled:opacity-50"
              >
                <RefreshCw className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                Retry
              </button>
            )}
            <button
              type="button"
              onClick={() => void handleDiscard()}
              disabled={actionBusy}
              className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs border border-[var(--border-hairline,rgba(237,237,237,0.12))] text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)] cursor-pointer disabled:opacity-50"
            >
              <Trash2 className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
              Discard
            </button>
          </div>
        </div>
      )}

      {/* Sources Preview */}
      {draft.sources.length > 0 && (
        <div className="space-y-1.5">
          <h4 className="text-xs font-medium text-[var(--text-secondary,#A1A1A6)]">
            Extracted sources
          </h4>
          <ul className="flex flex-wrap gap-2">
            {draft.sources.map((src) => {
              const displayName = src.original_filename || 'Pasted text';
              const fileTypeBadge = getSourceFileTypeBadge(src);
              const metadataSummary =
                [
                  src.page_count !== null && src.page_count !== undefined
                    ? `${src.page_count} ${src.page_count === 1 ? 'page' : 'pages'}`
                    : null,
                  src.char_count !== null && src.char_count !== undefined
                    ? `${src.char_count.toLocaleString()} chars`
                    : null,
                ]
                  .filter(Boolean)
                  .join(' · ') || src.extraction_status;

              return (
                <li
                  key={src.source_id || src.id || src.original_filename || 'pasted'}
                  className="flex flex-col justify-between gap-2.5 min-w-[200px] flex-1 basis-[200px] max-w-full sm:max-w-[260px] rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] p-3 text-xs"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-hairline,rgba(237,237,237,0.1))] bg-[var(--bg-card,#19191B)] px-2 py-1 text-[11px] font-sans tabular-nums font-medium tracking-wide text-[var(--text-secondary,#A1A1A6)]">
                      <FileText
                        className="w-3.5 h-3.5 shrink-0 text-[var(--text-muted,#85858B)]"
                        strokeWidth={2}
                        aria-hidden="true"
                      />
                      <span>{fileTypeBadge}</span>
                    </span>
                    {src.extraction_status && metadataSummary !== src.extraction_status && (
                      <span
                        className={cn(
                          'text-[10px] font-sans tabular-nums uppercase tracking-wider truncate',
                          src.extraction_status === 'FAILED'
                            ? 'text-[var(--semantic-negative,#E5484D)]'
                            : 'text-[var(--text-muted,#85858B)]',
                        )}
                      >
                        {src.extraction_status}
                      </span>
                    )}
                  </div>
                  <div className="min-w-0 space-y-0.5">
                    <span
                      className="block truncate font-medium text-[var(--text-primary,#EDEDED)]"
                      title={displayName}
                    >
                      {displayName}
                    </span>
                    <span className="block truncate font-sans tabular-nums text-[11px] text-[var(--text-muted,#85858B)]">
                      {metadataSummary}
                    </span>
                  </div>
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {/* Extracted text preview */}
      {draft.extracted_text_preview && (
        <div className="space-y-1">
          <h4 className="text-xs font-medium text-[var(--text-secondary,#A1A1A6)]">
            Extracted preview
          </h4>
          <p className="rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] p-3 text-xs text-[var(--text-secondary,#A1A1A6)] whitespace-pre-wrap max-h-36 overflow-y-auto">
            {draft.extracted_text_preview}
          </p>
        </div>
      )}

      {/* Editable Title & Summary in AWAITING_REVIEW */}
      {isAwaitingReview && (
        <div className="space-y-3">
          <div className="space-y-1">
            <label
              htmlFor={`ingest-title-${draft.ingest_id}`}
              className="block text-xs font-medium text-[var(--text-secondary,#A1A1A6)]"
            >
              Title
            </label>
            <input
              id={`ingest-title-${draft.ingest_id}`}
              type="text"
              value={titleInput}
              onChange={(e) => setTitleInput(e.target.value)}
              className="w-full rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.12))] bg-[var(--bg-raised,#232325)] px-3 py-2 text-sm text-[var(--text-primary,#EDEDED)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring,#7CA6F8)]"
            />
          </div>

          <div className="space-y-1">
            <label
              htmlFor={`ingest-summary-${draft.ingest_id}`}
              className="block text-xs font-medium text-[var(--text-secondary,#A1A1A6)]"
            >
              Summary
            </label>
            <textarea
              id={`ingest-summary-${draft.ingest_id}`}
              rows={3}
              value={summaryInput}
              onChange={(e) => setSummaryInput(e.target.value)}
              className="w-full rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.12))] bg-[var(--bg-raised,#232325)] px-3 py-2 text-sm text-[var(--text-primary,#EDEDED)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring,#7CA6F8)]"
            />
          </div>
        </div>
      )}

      {/* Non-blocking Overlap Warnings (0.80 <= score < 0.90) */}
      {draft.warnings.length > 0 && (
        <div className="space-y-2" aria-label="Overlap warnings">
          <h4 className="text-xs font-medium text-[var(--text-secondary,#A1A1A6)] flex items-center gap-1.5">
            <AlertTriangle className="w-3.5 h-3.5 text-amber-400" strokeWidth={2} />
            Related memories (non-blocking)
          </h4>
          {draft.warnings.map((warning, idx) => (
            <div
              key={warning.warning_id ?? `${warning.existing_item_id}-${idx}`}
              className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-xs space-y-1"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium">{warning.existing_title}</span>
                <span className="font-sans tabular-nums text-amber-300">
                  {warning.similarity_score.toFixed(2)} similarity
                </span>
              </div>
              {warning.reason && (
                <p className="text-[var(--text-secondary,#A1A1A6)]">{warning.reason}</p>
              )}
            </div>
          ))}
        </div>
      )}

      {/* Mandatory Conflicts (>= 0.90 or EXACT_HASH_DUPLICATE) */}
      {pendingConflicts.length > 0 && (
        <div className="space-y-3" aria-label="Mandatory conflicts">
          <h4 className="text-xs font-medium text-[var(--semantic-negative,#E5484D)] flex items-center gap-1.5">
            <ShieldAlert className="w-3.5 h-3.5" strokeWidth={2} />
            Conflict resolution required
          </h4>
          {pendingConflicts.map((conflict) => {
            const chosen = selectedResolutions[conflict.conflict_id];
            return (
              <div
                key={conflict.conflict_id}
                className="rounded-xl border border-[rgba(229,72,77,0.35)] bg-[rgba(229,72,77,0.06)] p-3 space-y-3 text-xs"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-medium">
                    {conflict.existing_title || 'Existing memory'} ·{' '}
                    {formatMatchKind(conflict.match_kind)}
                  </span>
                  <span className="font-sans tabular-nums text-[var(--text-secondary,#A1A1A6)]">
                    {conflict.similarity_score.toFixed(2)} similarity
                  </span>
                </div>

                {conflict.reason && (
                  <p className="text-[var(--text-secondary,#A1A1A6)]">{conflict.reason}</p>
                )}

                {/* Side-by-side claims */}
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <div className="rounded-lg border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] p-2.5 space-y-1">
                    <p className="text-[11px] font-medium text-[var(--text-muted,#85858B)]">
                      Existing claims
                    </p>
                    {conflict.existing_claims && conflict.existing_claims.length > 0 ? (
                      <ul className="list-disc pl-4 space-y-0.5">
                        {conflict.existing_claims.map((claim, idx) => (
                          <li key={idx}>{claim}</li>
                        ))}
                      </ul>
                    ) : (
                      <p className="text-[var(--text-secondary,#A1A1A6)]">
                        {conflict.existing_summary || 'No extracted claims listed.'}
                      </p>
                    )}
                  </div>

                  <div className="rounded-lg border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] p-2.5 space-y-1">
                    <p className="text-[11px] font-medium text-[var(--text-muted,#85858B)]">
                      Incoming claims
                    </p>
                    {conflict.incoming_claims && conflict.incoming_claims.length > 0 ? (
                      <ul className="list-disc pl-4 space-y-0.5">
                        {conflict.incoming_claims.map((claim, idx) => (
                          <li key={idx}>{claim}</li>
                        ))}
                      </ul>
                    ) : (
                      <p className="text-[var(--text-secondary,#A1A1A6)]">
                        {summaryInput || draft.summary || 'No extracted claims listed.'}
                      </p>
                    )}
                  </div>
                </div>

                {/* 4 Conflict Action Buttons */}
                <div className="flex flex-wrap gap-2">
                  {CONFLICT_BUTTONS.map(({ action, label }) => {
                    const isSelected = chosen === action;
                    return (
                      <button
                        key={action}
                        type="button"
                        aria-pressed={isSelected}
                        disabled={actionBusy}
                        onClick={() => handleSelectResolution(conflict, action)}
                        className={cn(
                          'inline-flex items-center gap-1 rounded-lg px-2.5 py-1.5 text-xs font-medium border cursor-pointer disabled:opacity-50',
                          isSelected
                            ? 'border-[var(--accent,#4B83F2)] bg-[rgba(75,131,242,0.2)] text-[var(--text-primary,#EDEDED)]'
                            : 'border-[var(--border-hairline,rgba(237,237,237,0.12))] bg-[var(--bg-raised,#232325)] text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)]',
                        )}
                      >
                        {action === 'MERGE' && (
                          <GitMerge className="w-3 h-3" strokeWidth={2} aria-hidden="true" />
                        )}
                        {label}
                      </button>
                    );
                  })}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Review Actions Footer */}
      {isAwaitingReview && (
        <div className="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-[var(--border-hairline,rgba(237,237,237,0.08))]">
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => void handleDiscard()}
              disabled={actionBusy}
              className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs border border-[var(--border-hairline,rgba(237,237,237,0.12))] text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)] cursor-pointer disabled:opacity-50"
            >
              Discard
            </button>
            <button
              type="button"
              onClick={() => void handleSaveMetadata()}
              disabled={actionBusy}
              className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs border border-[var(--border-hairline,rgba(237,237,237,0.12))] text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)] cursor-pointer disabled:opacity-50"
            >
              Save edits
            </button>
          </div>

          <button
            type="button"
            onClick={() => void handleConfirm()}
            disabled={actionBusy || !allConflictsResolved}
            className="inline-flex items-center gap-1.5 rounded-lg px-4 py-1.5 text-xs font-medium bg-[var(--btn-primary-bg,#EDEDED)] text-[var(--btn-primary-ink,#141415)] cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
          >
            Save to memory
          </button>
        </div>
      )}
    </section>
  );
}

export function IngestReviewTray({ className }: { className?: string }) {
  const { activeDrafts } = useIngest({ autoHydrate: true });

  if (activeDrafts.length === 0) {
    return null;
  }

  return (
    <div className={cn('space-y-3', className)} aria-label="Pending uploads">
      {activeDrafts.map((draft) => (
        <IngestReviewCard key={draft.ingest_id} draft={draft} />
      ))}
    </div>
  );
}

export default IngestReviewCard;
