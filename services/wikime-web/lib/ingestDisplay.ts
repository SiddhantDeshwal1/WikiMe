import type { IngestDraftDTO, IngestStatus } from '@/lib/dtos';

export type PublicUploadStage =
  'Parsing' | 'Review' | 'Saving…' | 'Done' | 'Could not finish' | 'Discarded';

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
  displayStage: PublicUploadStage | string;
  displayMessage: string;
  canReview: boolean;
  canRetry: boolean;
}

/**
 * Maps internal ingest lifecycle states to user-facing public stages and messages,
 * preferring server-projected fields when present and never exposing raw enum names.
 */
export function getIngestDisplay(
  draft: Pick<
    IngestDraftDTO,
    'status' | 'display_stage' | 'display_message' | 'can_review' | 'can_retry' | 'failure'
  >,
): IngestDisplayProjection {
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
