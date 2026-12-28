export const NO_ANSWER_FALLBACK_MESSAGE = 'Nothing found in your saved knowledge.';
export const EMPTY_STREAM_ERROR_MESSAGE =
  'The response ended unexpectedly before completing. Please retry.';

export type ThinkingStage =
  | 'preparing'
  | 'understanding'
  | 'retrieving'
  | 'checking_evidence'
  | 'generating'
  | 'verifying'
  | 'unknown';

export const STAGE_ORDER: Record<Exclude<ThinkingStage, 'unknown'>, number> = {
  preparing: 0,
  understanding: 1,
  retrieving: 2,
  checking_evidence: 3,
  generating: 4,
  verifying: 5,
};

export function resolveStatusStage(parsed: Record<string, unknown> | null): ThinkingStage {
  const rawStage = typeof parsed?.stage === 'string' ? parsed.stage.trim().toLowerCase() : '';
  if (
    rawStage === 'preparing' ||
    rawStage === 'understanding' ||
    rawStage === 'retrieving' ||
    rawStage === 'checking_evidence' ||
    rawStage === 'generating' ||
    rawStage === 'verifying'
  ) {
    return rawStage;
  }
  if (rawStage) {
    return 'unknown';
  }

  const rawMessage = typeof parsed?.message === 'string' ? parsed.message.trim().toLowerCase() : '';
  if (rawMessage.startsWith('understanding')) {
    return 'understanding';
  }
  if (rawMessage === 'retrieving saved knowledge...' || rawMessage.startsWith('retrieving')) {
    return 'retrieving';
  }
  if (rawMessage.startsWith('checking evidence')) {
    return 'checking_evidence';
  }
  if (
    rawMessage === 'generating grounded answer...' ||
    rawMessage === 'generating answer...' ||
    rawMessage.startsWith('generating') ||
    rawMessage.startsWith('drafting grounded answer')
  ) {
    return 'generating';
  }
  if (rawMessage.startsWith('verifying')) {
    return 'verifying';
  }

  return 'unknown';
}
