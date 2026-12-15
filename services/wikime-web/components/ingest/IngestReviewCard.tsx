'use client';

import React, { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Clock,
  FileText,
  GitMerge,
  Loader2,
  PenLine,
  RefreshCw,
  ShieldAlert,
  Trash2,
} from 'lucide-react';
import { CompletionBurst } from '@/components/motion/CompletionBurst';
import {
  ThoughtChain,
  ThoughtChainContent,
  ThoughtChainItem,
  ThoughtChainStep,
  ThoughtChainTrigger,
  type ThoughtStepStatus,
} from '@/components/ui/thought-chain';
import { ApiError } from '@/lib/apiClient';
import { formatSourceExtractionStatus, getIngestDisplay } from '@/lib/ingestDisplay';
import { useIngest } from '@/hooks/useIngest';
import type {
  AssertionPreviewDTO,
  ConfirmIngestResolutionDTO,
  ExtractionWarningDTO,
  IngestConflictAction,
  IngestConflictDTO,
  IngestDraftDTO,
  IngestSourceDTO,
} from '@/lib/dtos';
import { POLLABLE_INGEST_STATUSES, useIngestStore } from '@/stores/ingestStore';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';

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
    const base = filename.split(/[\\/]/).pop() ?? filename;
    const lowerBase = base.toLowerCase();
    if (lowerBase === 'dockerfile') return 'DOCKERFILE';
    if (lowerBase === 'makefile') return 'MAKEFILE';
    const dotIndex = base.lastIndexOf('.');
    if (dotIndex > 0 && dotIndex < base.length - 1) {
      const ext = base.slice(dotIndex + 1).toLowerCase();
      if (ext === 'pdf') return 'PDF';
      if (ext === 'docx' || ext === 'doc') return 'DOCX';
      if (ext === 'md' || ext === 'markdown') return 'MD';
      if (ext === 'txt' || ext === 'text') return 'TXT';
      if (/^[a-z0-9]{1,8}$/.test(ext)) return ext.toUpperCase();
    }
  }
  const mime = (src.detected_mime || src.declared_mime || '').toLowerCase();
  if (mime.includes('pdf')) return 'PDF';
  if (mime.includes('wordprocessingml') || mime.includes('msword')) return 'DOCX';
  if (mime.includes('markdown')) return 'MD';
  if (mime.includes('text/plain')) return 'TXT';
  return src.source_kind === 'pasted_text' ? 'NOTE' : 'FILE';
}

const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;

function formatDraftExpiryUtc(draft: IngestDraftDTO): string | null {
  let expiryMs = Number.NaN;
  if (draft.expires_at) {
    expiryMs = Date.parse(draft.expires_at);
  }
  if (Number.isNaN(expiryMs) && draft.created_at) {
    const createdMs = Date.parse(draft.created_at);
    if (!Number.isNaN(createdMs)) {
      expiryMs = createdMs + SEVEN_DAYS_MS;
    }
  }
  if (Number.isNaN(expiryMs)) {
    return null;
  }
  const formatted = new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(new Date(expiryMs));
  return `${formatted} UTC`;
}

function formatVerificationLabel(status?: string): string {
  switch ((status || '').toUpperCase()) {
    case 'SUPPORTED':
      return 'Supported';
    case 'PARTIALLY_SUPPORTED':
      return 'Partially supported';
    case 'UNSUPPORTED':
    case 'NOT_SUPPORTED':
      return 'Unsupported';
    case 'CONTRADICTED':
      return 'Contradicted';
    case 'PENDING':
    case 'UNVERIFIED':
      return 'Unverified';
    default:
      return status ? status.replace(/_/g, ' ').toLowerCase() : 'Needs review';
  }
}

function formatExtractionWarningIssue(issue: unknown): string {
  if (typeof issue === 'string') return issue;
  if (issue && typeof issue === 'object') {
    const maybeMsg = (issue as { message?: unknown; reason?: unknown; code?: unknown }).message;
    if (typeof maybeMsg === 'string' && maybeMsg.trim()) return maybeMsg;
    const maybeReason = (issue as { reason?: unknown }).reason;
    if (typeof maybeReason === 'string' && maybeReason.trim()) return maybeReason;
    const maybeCode = (issue as { code?: unknown }).code;
    if (typeof maybeCode === 'string' && maybeCode.trim()) return maybeCode;
  }
  return String(issue);
}

function getWarningBadgeLabel(warning: ExtractionWarningDTO): string {
  if (warning.verification_status) {
    return formatVerificationLabel(warning.verification_status);
  }
  return warning.type.replace(/_/g, ' ').toLowerCase();
}

export interface IngestReviewCardProps {
  draft: IngestDraftDTO;
  className?: string;
}

export function IngestReviewCard({ draft: propDraft, className }: IngestReviewCardProps) {
  const upsertDraft = useIngestStore((s) => s.upsertDraft);
  const storedDraft = useIngestStore((s) => s.drafts[propDraft.ingest_id]);
  const draft = storedDraft ?? propDraft;
  const isIncognitoMode = useUIStore((s) => s.isIncognitoMode);

  const {
    patchDraft,
    confirmDraft,
    resolveConflict,
    discardDraft,
    retryDraft,
    fetchDraftAssertions,
    submitDraftCorrection,
  } = useIngest({
    autoHydrate: false,
  });

  useEffect(() => {
    if (!storedDraft) {
      upsertDraft(propDraft);
      return;
    }
    if (propDraft.review_revision > storedDraft.review_revision) {
      upsertDraft(propDraft);
      return;
    }
    if (
      propDraft.review_revision === storedDraft.review_revision &&
      Date.parse(propDraft.updated_at) > Date.parse(storedDraft.updated_at)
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
  const [showAssertions, setShowAssertions] = useState(false);
  const [loadedAssertions, setLoadedAssertions] = useState<AssertionPreviewDTO[]>(
    draft.assertion_previews ?? [],
  );
  const [loadingMoreAssertions, setLoadingMoreAssertions] = useState(false);
  const [assertionsLoadError, setAssertionsLoadError] = useState<string | null>(null);
  const [showCorrectionForm, setShowCorrectionForm] = useState(false);
  const [correctionText, setCorrectionText] = useState('');
  const [selectedSupersedeIds, setSelectedSupersedeIds] = useState<string[]>([]);
  const [expandedSteps, setExpandedSteps] = useState<Record<string, boolean>>({});

  useEffect(() => {
    setTitleInput(draft.title ?? '');
    setSummaryInput(draft.summary ?? '');
    setSelectedResolutions({});
  }, [draft.ingest_id, draft.review_revision, draft.title, draft.summary]);

  useEffect(() => {
    setLoadedAssertions(draft.assertion_previews ?? []);
    setAssertionsLoadError(null);
  }, [draft.ingest_id, draft.review_revision, draft.source_revision_id, draft.assertion_previews]);

  useEffect(() => {
    setCorrectionText('');
    setSelectedSupersedeIds([]);
    setShowCorrectionForm(false);
    setExpandedSteps({});
  }, [draft.ingest_id]);

  const pendingConflicts = useMemo(
    () => draft.conflicts.filter(isMandatoryPendingConflict),
    [draft.conflicts],
  );

  const allConflictsResolved = pendingConflicts.every(
    (conflict) => selectedResolutions[conflict.conflict_id] !== undefined,
  );

  const display = useMemo(() => getIngestDisplay(draft), [draft]);

  const isParsing =
    draft.status === 'QUEUED' || draft.status === 'EXTRACTING' || draft.status === 'ANALYZING';
  const isAwaitingReview = draft.status === 'AWAITING_REVIEW';
  const isSaving = draft.status === 'INDEXING';
  const isIndexed = draft.status === 'INDEXED';
  const isFailed = draft.status === 'FAILED';
  const isDiscarded = draft.status === 'DISCARDED';
  const isProcessing = POLLABLE_INGEST_STATUSES.has(draft.status);
  const isAnalysisStale = draft.analysis_status === 'STALE';
  const formattedExpiry = useMemo(() => formatDraftExpiryUtc(draft), [draft]);
  const extractionWarnings = draft.extraction_warnings ?? [];
  const totalAssertionsCount = Math.max(draft.total_assertions_count ?? 0, loadedAssertions.length);
  const hasMoreAssertions = loadedAssertions.length < totalAssertionsCount;

  const parsingStatus: ThoughtStepStatus = isParsing
    ? 'active'
    : isFailed && !draft.title && !draft.extracted_text_preview
      ? 'error'
      : 'done';

  const reviewStatus: ThoughtStepStatus = isParsing
    ? 'pending'
    : isAwaitingReview
      ? 'active'
      : isSaving || isIndexed
        ? 'done'
        : isFailed && (draft.title || draft.extracted_text_preview)
          ? 'done'
          : 'pending';

  const finalStatus: ThoughtStepStatus = isFailed
    ? 'error'
    : isIndexed
      ? 'done'
      : isSaving
        ? 'active'
        : 'pending';

  const finalStepLabel = isFailed ? 'Could not finish' : isSaving ? 'Saving…' : 'Done';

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
    if (actionBusy || !isAwaitingReview || !allConflictsResolved || isAnalysisStale) return;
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

  const handleLoadMoreAssertions = async () => {
    if (loadingMoreAssertions || !hasMoreAssertions) return;
    setLoadingMoreAssertions(true);
    setAssertionsLoadError(null);
    try {
      const page = await fetchDraftAssertions(draft.ingest_id, 20, loadedAssertions.length);
      setLoadedAssertions((prev) => {
        const seen = new Set(prev.map((item) => item.assertion_id));
        const nextItems = page.items.filter((item) => !seen.has(item.assertion_id));
        return [...prev, ...nextItems];
      });
    } catch (err) {
      setAssertionsLoadError(
        err instanceof Error ? err.message : 'Unable to load additional assertions.',
      );
    } finally {
      setLoadingMoreAssertions(false);
    }
  };

  const toggleSupersedeAssertion = (assertionId: string) => {
    setSelectedSupersedeIds((prev) =>
      prev.includes(assertionId) ? prev.filter((id) => id !== assertionId) : [...prev, assertionId],
    );
  };

  const handleSubmitCorrection = async () => {
    const trimmed = correctionText.trim();
    if (actionBusy || !isAwaitingReview || !trimmed) return;
    setActionBusy(true);
    setActionError(null);
    setConflictRefreshNotice(null);
    try {
      await submitDraftCorrection(draft.ingest_id, {
        review_revision: draft.review_revision,
        text: trimmed,
        supersedes_assertion_ids:
          selectedSupersedeIds.length > 0 ? selectedSupersedeIds : undefined,
      });
      setCorrectionText('');
      setSelectedSupersedeIds([]);
      setShowCorrectionForm(false);
    } catch (err) {
      handleActionError(err, 'Unable to submit factual correction.');
    } finally {
      setActionBusy(false);
    }
  };

  const isParsingOpen = expandedSteps.parsing ?? isParsing;
  const isReviewOpen = expandedSteps.review ?? isAwaitingReview;
  const isFinalOpen = expandedSteps.final ?? (isSaving || isIndexed || isFailed);

  return (
    <section
      aria-label={`Upload review ${draft.title || draft.sources[0]?.original_filename || draft.ingest_id}`}
      data-ingest-id={draft.ingest_id}
      data-status={draft.status}
      className={cn(
        'w-full max-w-[720px] mx-auto rounded-2xl border border-[var(--gx-border)] bg-[var(--bg-card,#19191B)] p-4 text-sm font-sans text-[var(--text-primary,#EDEDED)] space-y-3',
        className,
      )}
    >
      {/* Compact Header + Public Stage Badge */}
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
              {isIncognitoMode && !draft.conversation_id
                ? 'Saved to your library'
                : display.displayStage}
            </span>
          ) : (
            <span
              className={cn(
                'inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-medium border',
                isFailed
                  ? 'bg-[rgba(229,72,77,0.12)] text-[var(--semantic-negative-text,#ff8a8d)] border-[rgba(229,72,77,0.35)]'
                  : 'bg-[var(--bg-raised,#232325)] text-[var(--text-secondary,#A1A1A6)] border-[var(--border-hairline,rgba(237,237,237,0.08))]',
              )}
            >
              {display.displayStage}
            </span>
          )}
        </div>
      </div>

      {/* Notices */}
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

      {/* Compact Saving state after confirm acceptance */}
      {isSaving && (
        <div
          role="status"
          aria-live="polite"
          className="flex items-center justify-between gap-2 rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] px-3 py-2 text-xs text-[var(--text-secondary,#A1A1A6)]"
        >
          <span>{display.displayMessage}</span>
          <span className="font-medium text-[var(--text-primary,#EDEDED)]">Saving…</span>
        </div>
      )}

      {/* Inline ThoughtChain Lifecycle (Parsing -> Review -> Done / Could not finish) */}
      {!isDiscarded && (
        <ThoughtChain aria-label="Upload progress">
          {/* Step 1: Parsing */}
          <ThoughtChainStep
            status={parsingStatus}
            open={isParsingOpen}
            onOpenChange={(next) => setExpandedSteps((prev) => ({ ...prev, parsing: next }))}
          >
            <ThoughtChainTrigger>Parsing</ThoughtChainTrigger>
            <ThoughtChainContent>
              {isParsing && <ThoughtChainItem>{display.displayMessage}</ThoughtChainItem>}

              {draft.sources.length > 0 && (
                <ThoughtChainItem>
                  <ul className="flex flex-wrap gap-2 pt-1">
                    {draft.sources.map((src) => {
                      const displayName = src.original_filename || 'Pasted text';
                      const fileTypeBadge = getSourceFileTypeBadge(src);
                      const statusText = formatSourceExtractionStatus(src.extraction_status);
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
                          .join(' · ') || statusText;

                      return (
                        <li
                          key={src.source_id || src.id || src.original_filename || 'pasted'}
                          className="flex flex-col justify-between gap-2 min-w-[190px] flex-1 basis-[190px] max-w-full sm:max-w-[260px] rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] p-2.5 text-xs font-sans"
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-hairline,rgba(237,237,237,0.1))] bg-[var(--bg-card,#19191B)] px-2 py-0.5 text-[11px] font-sans tabular-nums font-medium tracking-wide text-[var(--text-secondary,#A1A1A6)]">
                              <FileText
                                className="w-3.5 h-3.5 shrink-0 text-[var(--text-muted,#85858B)]"
                                strokeWidth={2}
                                aria-hidden="true"
                              />
                              <span>{fileTypeBadge}</span>
                            </span>
                            {src.extraction_status && metadataSummary !== statusText && (
                              <span
                                className={cn(
                                  'text-[10px] font-sans tabular-nums tracking-wide truncate',
                                  src.extraction_status.toUpperCase() === 'FAILED'
                                    ? 'text-[var(--semantic-negative,#E5484D)]'
                                    : 'text-[var(--text-muted,#85858B)]',
                                )}
                              >
                                {statusText}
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
                </ThoughtChainItem>
              )}

              {draft.extracted_text_preview && (
                <ThoughtChainItem>
                  <div className="space-y-1 pt-1">
                    <h4 className="text-xs font-medium text-[var(--text-secondary,#A1A1A6)]">
                      Extracted preview
                    </h4>
                    <p className="rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)] p-3 text-xs font-sans text-[var(--text-secondary,#A1A1A6)] whitespace-pre-wrap max-h-36 overflow-y-auto">
                      {draft.extracted_text_preview}
                    </p>
                  </div>
                </ThoughtChainItem>
              )}
            </ThoughtChainContent>
          </ThoughtChainStep>

          {/* Step 2: Review */}
          <ThoughtChainStep
            status={reviewStatus}
            open={isReviewOpen}
            onOpenChange={(next) => setExpandedSteps((prev) => ({ ...prev, review: next }))}
          >
            <ThoughtChainTrigger>Review</ThoughtChainTrigger>
            <ThoughtChainContent>
              {isParsing && (
                <ThoughtChainItem>Waiting for parsing to finish before review.</ThoughtChainItem>
              )}

              {!isIndexed && !isDiscarded && (
                <ThoughtChainItem>
                  <p
                    className="flex items-center gap-1.5 text-xs text-[var(--text-muted,#85858B)] min-w-0 break-words"
                    data-testid="draft-retention-notice"
                  >
                    <Clock className="w-3.5 h-3.5 shrink-0" strokeWidth={2} aria-hidden="true" />
                    <span>
                      Unconfirmed drafts expire after 7 days
                      {formattedExpiry ? ` (expires ${formattedExpiry})` : ''}.
                    </span>
                  </p>
                </ThoughtChainItem>
              )}

              {isAnalysisStale && (
                <ThoughtChainItem>
                  <div
                    role="status"
                    className="flex items-start gap-2 rounded-xl border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-xs text-amber-200 min-w-0"
                  >
                    <AlertTriangle
                      className="w-4 h-4 shrink-0 mt-0.5 text-amber-400"
                      strokeWidth={2}
                      aria-hidden="true"
                    />
                    <span className="break-words">
                      Draft content changed—re-analysis is required before saving to memory.
                    </span>
                  </div>
                </ThoughtChainItem>
              )}

              {isAwaitingReview && (
                <ThoughtChainItem>
                  <div className="space-y-3 pt-1">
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
                        className="w-full rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.12))] bg-[var(--bg-raised,#232325)] px-3 py-2 text-sm font-sans text-[var(--text-primary,#EDEDED)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring,#7CA6F8)]"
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
                        className="w-full rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.12))] bg-[var(--bg-raised,#232325)] px-3 py-2 text-sm font-sans text-[var(--text-primary,#EDEDED)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring,#7CA6F8)]"
                      />
                    </div>
                  </div>
                </ThoughtChainItem>
              )}

              {draft.warnings.length > 0 && (
                <ThoughtChainItem>
                  <div className="space-y-2 pt-1" aria-label="Overlap warnings">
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
                </ThoughtChainItem>
              )}

              {extractionWarnings.length > 0 && (
                <ThoughtChainItem>
                  <div className="space-y-2 pt-1" aria-label="Extraction and verification warnings">
                    <h4 className="text-xs font-medium text-[var(--text-secondary,#A1A1A6)] flex items-center gap-1.5">
                      <AlertTriangle
                        className="w-3.5 h-3.5 text-amber-400 shrink-0"
                        strokeWidth={2}
                        aria-hidden="true"
                      />
                      Extraction &amp; verification notices
                    </h4>
                    <ul className="space-y-2">
                      {extractionWarnings.map((warning, idx) => {
                        const badgeLabel = getWarningBadgeLabel(warning);
                        const isContradicted =
                          (warning.verification_status || '').toUpperCase() === 'CONTRADICTED';
                        const issues = Array.isArray(warning.issues) ? warning.issues : [];
                        return (
                          <li
                            key={warning.assertion_id ?? `${warning.type}-${idx}`}
                            className={cn(
                              'rounded-xl border p-3 text-xs space-y-1.5 min-w-0',
                              isContradicted
                                ? 'border-[rgba(229,72,77,0.35)] bg-[rgba(229,72,77,0.08)]'
                                : 'border-amber-500/30 bg-amber-500/10',
                            )}
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2 min-w-0">
                              <span className="inline-flex items-center gap-1.5 font-medium text-[var(--text-primary,#EDEDED)]">
                                {isContradicted ? (
                                  <ShieldAlert
                                    className="w-3.5 h-3.5 shrink-0 text-[var(--semantic-negative,#E5484D)]"
                                    strokeWidth={2}
                                    aria-hidden="true"
                                  />
                                ) : (
                                  <AlertTriangle
                                    className="w-3.5 h-3.5 shrink-0 text-amber-400"
                                    strokeWidth={2}
                                    aria-hidden="true"
                                  />
                                )}
                                <span>{badgeLabel}</span>
                              </span>
                            </div>
                            {(warning.text || warning.message) && (
                              <p className="text-[var(--text-primary,#EDEDED)] break-words">
                                {warning.text || warning.message}
                              </p>
                            )}
                            {issues.length > 0 && (
                              <ul className="list-disc pl-4 space-y-0.5 text-[var(--text-secondary,#A1A1A6)]">
                                {issues.map((issue, issueIdx) => (
                                  <li key={issueIdx} className="break-words">
                                    {formatExtractionWarningIssue(issue)}
                                  </li>
                                ))}
                              </ul>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                </ThoughtChainItem>
              )}

              {totalAssertionsCount > 0 && (
                <ThoughtChainItem>
                  <div className="space-y-2 pt-1">
                    <button
                      type="button"
                      aria-expanded={showAssertions}
                      onClick={() => setShowAssertions((prev) => !prev)}
                      className="w-full flex items-center justify-between gap-2 rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.1))] bg-[var(--bg-raised,#232325)] px-3 py-2 text-xs font-medium text-[var(--text-primary,#EDEDED)] hover:border-[var(--border-hairline,rgba(237,237,237,0.2))] cursor-pointer min-w-0"
                    >
                      <span className="truncate">
                        Inspect assertions &amp; source excerpts ({totalAssertionsCount})
                      </span>
                      {showAssertions ? (
                        <ChevronUp
                          className="w-4 h-4 shrink-0"
                          strokeWidth={2}
                          aria-hidden="true"
                        />
                      ) : (
                        <ChevronDown
                          className="w-4 h-4 shrink-0"
                          strokeWidth={2}
                          aria-hidden="true"
                        />
                      )}
                    </button>

                    {showAssertions && (
                      <div className="space-y-2 rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-raised,#232325)]/60 p-3">
                        <ul className="space-y-2.5">
                          {loadedAssertions.map((assertion) => {
                            const verificationLabel = formatVerificationLabel(
                              assertion.verification_status,
                            );
                            const statusUpper = assertion.verification_status.toUpperCase();
                            const isSupported = statusUpper === 'SUPPORTED';
                            const isContradicted = statusUpper === 'CONTRADICTED';

                            return (
                              <li
                                key={assertion.assertion_id}
                                className="rounded-lg border border-[var(--border-hairline,rgba(237,237,237,0.08))] bg-[var(--bg-card,#19191B)] p-2.5 space-y-2 min-w-0"
                              >
                                <div className="flex flex-wrap items-center gap-1.5 text-[11px] min-w-0">
                                  <span className="rounded-md border border-[var(--border-hairline,rgba(237,237,237,0.12))] bg-[var(--bg-raised,#232325)] px-1.5 py-0.5 font-medium text-[var(--text-secondary,#A1A1A6)]">
                                    {assertion.kind}
                                  </span>
                                  <span className="rounded-md border border-[var(--border-hairline,rgba(237,237,237,0.12))] bg-[var(--bg-raised,#232325)] px-1.5 py-0.5 text-[var(--text-muted,#85858B)]">
                                    {assertion.polarity}
                                  </span>
                                  <span
                                    className={cn(
                                      'inline-flex items-center gap-1 rounded-md border px-1.5 py-0.5 font-medium',
                                      isSupported
                                        ? 'border-[rgba(76,195,138,0.35)] bg-[rgba(76,195,138,0.1)] text-[var(--semantic-positive,#4CC38A)]'
                                        : isContradicted
                                          ? 'border-[rgba(229,72,77,0.35)] bg-[rgba(229,72,77,0.1)] text-[var(--semantic-negative,#E5484D)]'
                                          : 'border-amber-500/35 bg-amber-500/10 text-amber-300',
                                    )}
                                  >
                                    {isSupported ? (
                                      <CheckCircle2
                                        className="w-3 h-3 shrink-0"
                                        strokeWidth={2}
                                        aria-hidden="true"
                                      />
                                    ) : isContradicted ? (
                                      <ShieldAlert
                                        className="w-3 h-3 shrink-0"
                                        strokeWidth={2}
                                        aria-hidden="true"
                                      />
                                    ) : (
                                      <AlertTriangle
                                        className="w-3 h-3 shrink-0"
                                        strokeWidth={2}
                                        aria-hidden="true"
                                      />
                                    )}
                                    <span>{verificationLabel}</span>
                                  </span>
                                </div>

                                <p className="text-xs text-[var(--text-primary,#EDEDED)] break-words">
                                  {assertion.text}
                                </p>

                                {assertion.evidence_excerpts.length > 0 && (
                                  <div className="space-y-1.5 pt-1 border-t border-[var(--border-hairline,rgba(237,237,237,0.06))]">
                                    {assertion.evidence_excerpts.map((excerpt) => (
                                      <div
                                        key={excerpt.span_id}
                                        className="rounded-md bg-[var(--bg-raised,#232325)] p-2 space-y-1 min-w-0"
                                      >
                                        {excerpt.heading_path.length > 0 && (
                                          <p className="text-[11px] font-medium text-[var(--text-muted,#85858B)] break-words">
                                            {excerpt.heading_path.join(' › ')}
                                          </p>
                                        )}
                                        <blockquote className="text-xs text-[var(--text-secondary,#A1A1A6)] whitespace-pre-wrap break-words">
                                          {excerpt.quotation}
                                        </blockquote>
                                      </div>
                                    ))}
                                  </div>
                                )}
                              </li>
                            );
                          })}
                        </ul>

                        {assertionsLoadError && (
                          <p
                            className="text-xs text-[var(--semantic-negative,#E5484D)]"
                            role="status"
                          >
                            {assertionsLoadError}
                          </p>
                        )}

                        {hasMoreAssertions && (
                          <button
                            type="button"
                            disabled={loadingMoreAssertions}
                            onClick={() => void handleLoadMoreAssertions()}
                            className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs border border-[var(--border-hairline,rgba(237,237,237,0.12))] text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)] cursor-pointer disabled:opacity-50"
                          >
                            {loadingMoreAssertions
                              ? 'Loading assertions...'
                              : 'Load more assertions'}
                          </button>
                        )}
                      </div>
                    )}
                  </div>
                </ThoughtChainItem>
              )}

              {isAwaitingReview && (
                <ThoughtChainItem>
                  <div className="space-y-2 pt-1">
                    <button
                      type="button"
                      aria-expanded={showCorrectionForm}
                      onClick={() => setShowCorrectionForm((prev) => !prev)}
                      className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs border border-[var(--border-hairline,rgba(237,237,237,0.12))] text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)] cursor-pointer"
                    >
                      <PenLine
                        className="w-3.5 h-3.5 shrink-0"
                        strokeWidth={2}
                        aria-hidden="true"
                      />
                      <span>Submit factual correction</span>
                    </button>

                    {showCorrectionForm && (
                      <form
                        onSubmit={(e) => {
                          e.preventDefault();
                          void handleSubmitCorrection();
                        }}
                        className="space-y-3 rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.1))] bg-[var(--bg-raised,#232325)]/70 p-3"
                      >
                        <div className="space-y-1">
                          <label
                            htmlFor={`ingest-correction-${draft.ingest_id}`}
                            className="block text-xs font-medium text-[var(--text-secondary,#A1A1A6)]"
                          >
                            Factual correction
                          </label>
                          <textarea
                            id={`ingest-correction-${draft.ingest_id}`}
                            rows={3}
                            value={correctionText}
                            onChange={(e) => setCorrectionText(e.target.value)}
                            placeholder="Enter the corrected statement or clarification to re-analyze..."
                            className="w-full rounded-xl border border-[var(--border-hairline,rgba(237,237,237,0.12))] bg-[var(--bg-card,#19191B)] px-3 py-2 text-xs text-[var(--text-primary,#EDEDED)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring,#7CA6F8)]"
                          />
                        </div>

                        {loadedAssertions.length > 0 && (
                          <fieldset className="space-y-1.5">
                            <legend className="text-[11px] font-medium text-[var(--text-secondary,#A1A1A6)]">
                              Supersedes assertions (optional)
                            </legend>
                            <div className="space-y-1 max-h-36 overflow-y-auto">
                              {loadedAssertions.map((assertion) => (
                                <label
                                  key={assertion.assertion_id}
                                  className="flex items-start gap-2 text-xs text-[var(--text-secondary,#A1A1A6)] cursor-pointer min-w-0"
                                >
                                  <input
                                    type="checkbox"
                                    checked={selectedSupersedeIds.includes(assertion.assertion_id)}
                                    onChange={() =>
                                      toggleSupersedeAssertion(assertion.assertion_id)
                                    }
                                    className="mt-0.5 shrink-0"
                                  />
                                  <span className="break-words">{assertion.text}</span>
                                </label>
                              ))}
                            </div>
                          </fieldset>
                        )}

                        <div className="flex flex-wrap items-center gap-2">
                          <button
                            type="submit"
                            disabled={actionBusy || !correctionText.trim()}
                            className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium bg-[var(--btn-primary-bg,#EDEDED)] text-[var(--btn-primary-ink,#141415)] cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                          >
                            Apply correction
                          </button>
                          <button
                            type="button"
                            onClick={() => setShowCorrectionForm(false)}
                            disabled={actionBusy}
                            className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs border border-[var(--border-hairline,rgba(237,237,237,0.12))] text-[var(--text-secondary,#A1A1A6)] hover:text-[var(--text-primary,#EDEDED)] cursor-pointer disabled:opacity-50"
                          >
                            Cancel
                          </button>
                        </div>
                      </form>
                    )}
                  </div>
                </ThoughtChainItem>
              )}

              {pendingConflicts.length > 0 && (
                <ThoughtChainItem>
                  <div className="space-y-3 pt-1" aria-label="Mandatory conflicts">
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
                            <p className="text-[var(--text-secondary,#A1A1A6)]">
                              {conflict.reason}
                            </p>
                          )}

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
                                    <GitMerge
                                      className="w-3 h-3"
                                      strokeWidth={2}
                                      aria-hidden="true"
                                    />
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
                </ThoughtChainItem>
              )}

              {isAwaitingReview && (
                <ThoughtChainItem>
                  <div className="flex flex-wrap items-center justify-between gap-2 pt-3 border-t border-[var(--border-hairline,rgba(237,237,237,0.08))]">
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
                      disabled={actionBusy || !allConflictsResolved || isAnalysisStale}
                      className="inline-flex items-center gap-1.5 rounded-lg px-4 py-1.5 text-xs font-medium bg-[var(--btn-primary-bg,#EDEDED)] text-[var(--btn-primary-ink,#141415)] cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                    >
                      Save to memory
                    </button>
                  </div>
                </ThoughtChainItem>
              )}
            </ThoughtChainContent>
          </ThoughtChainStep>

          {/* Step 3: Done / Saving… / Could not finish */}
          <ThoughtChainStep
            status={finalStatus}
            isLast
            open={isFinalOpen}
            onOpenChange={(next) => setExpandedSteps((prev) => ({ ...prev, final: next }))}
          >
            <ThoughtChainTrigger>{finalStepLabel}</ThoughtChainTrigger>
            <ThoughtChainContent>
              {isSaving && (
                <ThoughtChainItem>
                  <span>{display.displayMessage}</span>
                </ThoughtChainItem>
              )}

              {isIndexed && (
                <ThoughtChainItem>
                  <div className="space-y-1">
                    <p className="text-xs font-medium text-[var(--semantic-positive,#4CC38A)]">
                      {display.displayMessage}
                    </p>
                    {isIncognitoMode && !draft.conversation_id && (
                      <p className="text-xs text-[var(--text-secondary,#A1A1A6)]">
                        Saved to your library (temporary chat was not saved to history).
                      </p>
                    )}
                  </div>
                </ThoughtChainItem>
              )}

              {isFailed && (
                <ThoughtChainItem>
                  <div className="rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] p-3 space-y-2">
                    <p className="text-xs font-medium text-[var(--semantic-negative-text,#ff8a8d)]">
                      {display.displayMessage}
                    </p>
                    <div className="flex flex-wrap items-center gap-2">
                      {display.canRetry && (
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
                </ThoughtChainItem>
              )}
            </ThoughtChainContent>
          </ThoughtChainStep>
        </ThoughtChain>
      )}

      {isDiscarded && (
        <p className="text-xs text-[var(--text-muted,#85858B)]">{display.displayMessage}</p>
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
