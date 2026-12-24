import type {
  IngestDraftDTO,
  IngestSourceDTO,
  IngestStatus,
  SourceLifecycleState,
} from '@/lib/dtos';

export type PublicUploadStage =
  'Parsing' | 'Review' | 'Saving…' | 'Done' | 'Could not finish' | 'Discarded';

export type SourceStateLabel =
  'Received' | 'Source searchable' | 'Organizing' | 'Needs review' | 'Failed';

export type SourceStateTone = 'neutral' | 'info' | 'positive' | 'warning' | 'negative';

export interface SourceLifecycleDisplay {
  state: SourceLifecycleState;
  label: SourceStateLabel;
  message: string;
  tone: SourceStateTone;
  canReview: boolean;
  canRetry: boolean;
}

const RAW_INTERNAL_STATUSES = new Set<string>([
  'QUEUED',
  'EXTRACTING',
  'ANALYZING',
  'AWAITING_REVIEW',
  'INDEXING',
  'INDEXED',
  'FAILED',
  'DISCARDED',
]);

export interface IngestDisplayProjection {
  displayStage: PublicUploadStage | SourceStateLabel | string;
  displayMessage: string;
  canReview: boolean;
  canRetry: boolean;
  sourceState?: SourceLifecycleState | null;
  sourceStateDisplay?: SourceLifecycleDisplay | null;
}

/**
 * Projects the 5-state V1_053 source lifecycle enum into calm user-facing labels and tone.
 */
export function getSourceLifecycleDisplay(
  sourceState: SourceLifecycleState,
  enrichmentStatus?: string | null,
  failureMessage?: string | null,
): SourceLifecycleDisplay {
  const normalizedEnrich = (enrichmentStatus ?? '').trim().toLowerCase();

  switch (sourceState) {
    case 'received':
      return {
        state: 'received',
        label: 'Received',
        message: 'Upload received — preparing search',
        tone: 'neutral',
        canReview: false,
        canRetry: false,
      };
    case 'source_searchable':
      return {
        state: 'source_searchable',
        label: 'Source searchable',
        message:
          normalizedEnrich === 'degraded_unknown' || normalizedEnrich === 'failed'
            ? 'Searchable from source text — structured organization incomplete'
            : 'Saved and searchable from source text',
        tone: 'positive',
        canReview: false,
        canRetry: false,
      };
    case 'organizing':
      return {
        state: 'organizing',
        label: 'Organizing',
        message: 'Organizing details while source remains searchable',
        tone: 'info',
        canReview: false,
        canRetry: false,
      };
    case 'needs_review':
      return {
        state: 'needs_review',
        label: 'Needs review',
        message: 'Ready for your review',
        tone: 'warning',
        canReview: true,
        canRetry: false,
      };
    case 'failed':
      return {
        state: 'failed',
        label: 'Failed',
        message: failureMessage?.trim() || 'Could not finish processing this upload.',
        tone: 'negative',
        canReview: false,
        canRetry: true,
      };
  }
}

/**
 * Extracts unreadable page numbers from explicit metadata or extraction error messages.
 */
export function extractUnreadablePages(
  source: Pick<IngestSourceDTO, 'unreadable_pages' | 'extraction_error_message'>,
): number[] {
  const pages = new Set<number>();
  if (Array.isArray(source.unreadable_pages)) {
    for (const p of source.unreadable_pages) {
      if (typeof p === 'number' && Number.isInteger(p) && p > 0) {
        pages.add(p);
      }
    }
  }
  const msg = source.extraction_error_message ?? '';
  if (msg) {
    const match = msg.match(/pages?\s+([0-9,\sand–-]+)/i);
    if (match?.[1]) {
      const rangeParts = match[1].split(/[,&]|\band\b/i);
      for (const part of rangeParts) {
        const trimmed = part.trim();
        const rangeMatch = trimmed.match(/^(\d+)\s*[–-]\s*(\d+)$/);
        if (rangeMatch) {
          const start = Number(rangeMatch[1]);
          const end = Number(rangeMatch[2]);
          if (start > 0 && end >= start && end - start <= 200) {
            for (let n = start; n <= end; n += 1) {
              pages.add(n);
            }
          }
        } else if (/^\d+$/.test(trimmed)) {
          const num = Number(trimmed);
          if (num > 0) pages.add(num);
        }
      }
    }
  }
  return Array.from(pages).sort((a, b) => a - b);
}

/**
 * Maps internal ingest lifecycle states or V1_053 source_state values to user-facing
 * public stages and messages, never exposing raw enum names.
 */
export function getIngestDisplay(
  draft: Pick<
    IngestDraftDTO,
    | 'status'
    | 'display_stage'
    | 'display_message'
    | 'can_review'
    | 'can_retry'
    | 'failure'
    | 'source_state'
    | 'enrichment_status'
  >,
): IngestDisplayProjection {
  if (draft.source_state) {
    const sourceStateDisplay = getSourceLifecycleDisplay(
      draft.source_state,
      draft.enrichment_status,
      draft.failure?.message,
    );
    const rawServerMessage = draft.display_message?.trim();
    const displayMessage =
      rawServerMessage && !RAW_INTERNAL_STATUSES.has(rawServerMessage.toUpperCase())
        ? rawServerMessage
        : sourceStateDisplay.message;

    return {
      displayStage: sourceStateDisplay.label,
      displayMessage,
      canReview: draft.can_review ?? sourceStateDisplay.canReview,
      canRetry:
        draft.can_retry ?? (draft.source_state === 'failed' && draft.failure?.retryable !== false),
      sourceState: draft.source_state,
      sourceStateDisplay,
    };
  }

  let fallbackStage: PublicUploadStage;
  let fallbackMessage: string;

  switch (draft.status as IngestStatus) {
    case 'QUEUED':
    case 'EXTRACTING':
    case 'ANALYZING':
      fallbackStage = 'Parsing';
      fallbackMessage = 'Preparing your review';
      break;
    case 'AWAITING_REVIEW':
      fallbackStage = 'Review';
      fallbackMessage = 'Ready for review';
      break;
    case 'INDEXING':
      fallbackStage = 'Saving…';
      fallbackMessage = 'Saving to memory…';
      break;
    case 'INDEXED':
      fallbackStage = 'Done';
      fallbackMessage = 'Done — saved to memory and available for questions';
      break;
    case 'FAILED':
      fallbackStage = 'Could not finish';
      fallbackMessage =
        draft.failure?.message?.trim() || 'Could not finish processing this upload.';
      break;
    case 'DISCARDED':
      fallbackStage = 'Discarded';
      fallbackMessage = 'Discarded';
      break;
    default:
      fallbackStage = 'Parsing';
      fallbackMessage = 'Preparing your review';
      break;
  }

  const rawServerStage = draft.display_stage?.trim();
  const displayStage =
    rawServerStage && !RAW_INTERNAL_STATUSES.has(rawServerStage.toUpperCase())
      ? rawServerStage
      : fallbackStage;

  const rawServerMessage = draft.display_message?.trim();
  const displayMessage =
    rawServerMessage && !RAW_INTERNAL_STATUSES.has(rawServerMessage.toUpperCase())
      ? rawServerMessage
      : fallbackMessage;

  return {
    displayStage,
    displayMessage,
    canReview: draft.can_review ?? draft.status === 'AWAITING_REVIEW',
    canRetry: draft.can_retry ?? (draft.status === 'FAILED' && draft.failure?.retryable !== false),
    sourceState: null,
    sourceStateDisplay: null,
  };
}

export function formatSourceExtractionStatus(status?: string | null): string {
  const normalized = (status ?? '').trim().toUpperCase();
  switch (normalized) {
    case 'PENDING':
    case 'QUEUED':
      return 'Preparing';
    case 'EXTRACTING':
      return 'Reading';
    case 'EXTRACTED':
    case 'COMPLETED':
      return 'Ready';
    case 'PARTIAL':
      return 'Partially extracted';
    case 'FAILED':
      return 'Could not extract';
    default:
      return status?.trim() || 'Preparing';
  }
}

export function toChatRouteId(conversationIdOrChatId: string): string {
  const trimmed = conversationIdOrChatId.trim();
  if (/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(trimmed)) {
    return trimmed.replace(/-/g, '').toLowerCase();
  }
  return trimmed;
}

export function isValidChatIdentifier(value: string): boolean {
  const trimmed = value.trim();
  return (
    /^[a-f0-9]{32}$/i.test(trimmed) ||
    /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(trimmed)
  );
}

export function normalizeConversationCompareKey(value: string | null | undefined): string {
  if (!value) return '';
  const trimmed = value.trim();
  if (isValidChatIdentifier(trimmed)) {
    return trimmed.replace(/-/g, '').toLowerCase();
  }
  return trimmed;
}

export function matchesConversationId(
  a: string | null | undefined,
  b: string | null | undefined,
): boolean {
  const normA = normalizeConversationCompareKey(a);
  const normB = normalizeConversationCompareKey(b);
  return Boolean(normA && normB && normA === normB);
}
