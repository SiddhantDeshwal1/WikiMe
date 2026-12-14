'use client';

import React from 'react';
import { AlertCircle, AlertTriangle, HelpCircle, Scale } from 'lucide-react';
import { ChatMessageDTO, ClarificationPromptDTO } from '@/lib/dtos';
import { RichContent } from '../typography/RichContent';
import { CitationCardsTray } from './CitationCardsTray';
import { WikiMeAvatar } from './StreamingMessage';

export interface ChatMessageProps {
  message: ChatMessageDTO;
  className?: string;
  onSelectClarificationOption?: (option: string) => void;
  canSelectClarificationOptions?: boolean;
  isStreaming?: boolean;
}

function normalizeClarificationOptions(rawOptions: unknown): string[] | undefined {
  if (!Array.isArray(rawOptions)) return undefined;
  const normalized = rawOptions
    .filter((opt): opt is string => typeof opt === 'string' && opt.trim().length > 0)
    .map((opt) => opt.trim())
    .slice(0, 4);
  return normalized.length > 0 ? normalized : undefined;
}

/**
 * Extracts a structured clarification prompt from either a live assistant message
 * or a persisted message hydrated from retrieval_metadata.
 */
export function extractClarification(message: ChatMessageDTO): ClarificationPromptDTO | null {
  if (message.role !== 'assistant' || message.status === 'error') {
    return null;
  }

  const meta =
    message.retrieval_metadata &&
    typeof message.retrieval_metadata === 'object' &&
    !Array.isArray(message.retrieval_metadata)
      ? message.retrieval_metadata
      : null;

  const metaClarification =
    meta?.clarification &&
    typeof meta.clarification === 'object' &&
    !Array.isArray(meta.clarification)
      ? (meta.clarification as Record<string, unknown>)
      : null;

  const source = message.clarification
    ? (message.clarification as unknown as Record<string, unknown>)
    : metaClarification;

  const isMarkedClarification =
    message.status === 'clarification' ||
    meta?.interaction_kind === 'clarification' ||
    Boolean(source);

  if (!isMarkedClarification) {
    return null;
  }

  const rawQuestion = typeof source?.question === 'string' ? source.question.trim() : '';
  const question = rawQuestion || message.content.trim();
  if (!question) {
    return null;
  }

  const rawRequestId = typeof source?.request_id === 'string' ? source.request_id.trim() : '';
  const options = normalizeClarificationOptions(source?.options);

  return {
    request_id: rawRequestId || message.id,
    question,
    ...(options ? { options } : {}),
  };
}

function getRetrievalMetadata(message: ChatMessageDTO): Record<string, unknown> | null {
  return message.retrieval_metadata &&
    typeof message.retrieval_metadata === 'object' &&
    !Array.isArray(message.retrieval_metadata)
    ? message.retrieval_metadata
    : null;
}

function extractStringList(raw: unknown): string[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((item) => {
      if (typeof item === 'string') return item.trim();
      if (item && typeof item === 'object' && !Array.isArray(item)) {
        const obj = item as Record<string, unknown>;
        const candidate = obj.description ?? obj.summary ?? obj.reason ?? obj.message;
        if (typeof candidate === 'string') return candidate.trim();
      }
      return '';
    })
    .filter((entry) => entry.length > 0);
}

interface ErrorPresentation {
  badge: string;
  guidance: string | null;
}

function getErrorPresentation(errorCode: string | null): ErrorPresentation | null {
  if (!errorCode) return null;
  switch (errorCode) {
    case 'KNOWLEDGE_CHANGED':
      return {
        badge: 'Knowledge updated',
        guidance:
          'Your saved knowledge changed while preparing this answer. Retry your question to answer from the latest saved notes.',
      };
    case 'VERIFICATION_FAILED':
      return {
        badge: 'Verification failed',
        guidance:
          'The response could not be fully verified against your saved sources. Try rephrasing or narrowing your question.',
      };
    case 'PROVIDER_UNAVAILABLE':
      return {
        badge: 'Provider unavailable',
        guidance:
          'The model or verification service is temporarily unavailable. Please retry in a moment.',
      };
    default:
      return {
        badge: errorCode,
        guidance: null,
      };
  }
}

export function ChatMessage({
  message,
  className = '',
  onSelectClarificationOption,
  canSelectClarificationOptions = true,
  isStreaming = false,
}: ChatMessageProps) {
  const isUser = message.role === 'user';
  const isError = message.status === 'error' || message.status === 'failed';
  const clarification = extractClarification(message);
  const optionsEnabled = canSelectClarificationOptions && !isStreaming;
  const meta = getRetrievalMetadata(message);
  const outcome =
    typeof meta?.outcome === 'string' && meta.outcome.trim()
      ? meta.outcome.trim().toLowerCase()
      : null;
  const missingInformation = extractStringList(meta?.missing_information);
  const conflicts = extractStringList(meta?.conflicts);
  const snapshotDisclaimer =
    typeof meta?.snapshot_disclaimer === 'string' && meta.snapshot_disclaimer.trim()
      ? meta.snapshot_disclaimer.trim()
      : null;
  const errorCode =
    typeof meta?.error_code === 'string' && meta.error_code.trim()
      ? meta.error_code.trim().toUpperCase()
      : null;
  const errorPresentation = getErrorPresentation(errorCode);

  if (isUser) {
    return (
      <div className={`flex justify-end w-full ${className}`}>
        {/* User Message */}
        <div className="max-w-[85%] md:max-w-[70%] bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--text-primary)] rounded-xl px-4 py-3 text-sm leading-6 break-words whitespace-pre-wrap select-text">
          {message.content}
        </div>
      </div>
    );
  }

  // Assistant Message: Left-aligned with WikiMe icon on left
  return (
    <div className={`max-w-[760px] w-full flex items-start gap-3 bg-transparent ${className}`}>
      {/* WikiMe Avatar (24px) on left */}
      <div className="pt-1 shrink-0">
        <WikiMeAvatar size={24} />
      </div>

      {/* Assistant Content Container */}
      <div className="flex-1 min-w-0">
        {isError ? (
          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] px-3.5 py-3 text-sm text-[var(--semantic-negative-text,#ff8a8d)]"
          >
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" strokeWidth={2} aria-hidden="true" />
            <div className="min-w-0 flex-1 space-y-1.5">
              {errorPresentation && (
                <div className="flex flex-wrap items-center gap-2">
                  <span className="inline-flex items-center rounded-md border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.16)] px-2 py-0.5 text-[11px] font-medium">
                    {errorPresentation.badge}
                  </span>
                  {errorCode && errorPresentation.badge !== errorCode && (
                    <span className="text-[11px] font-mono opacity-80">{errorCode}</span>
                  )}
                </div>
              )}
              <span className="block leading-5">{message.content}</span>
              {errorPresentation?.guidance && (
                <p className="text-xs leading-4 opacity-90">{errorPresentation.guidance}</p>
              )}
            </div>
          </div>
        ) : clarification ? (
          <div
            data-clarification-card="true"
            className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] px-4 py-3.5 space-y-3"
          >
            <div className="flex items-center gap-2 text-xs font-medium text-[var(--text-secondary)]">
              <HelpCircle
                className="w-4 h-4 shrink-0 text-[var(--accent-ring,#7CA6F8)]"
                strokeWidth={2}
                aria-hidden="true"
              />
              <span>Clarification needed</span>
            </div>

            <RichContent content={clarification.question} />

            {clarification.options && clarification.options.length > 0 && (
              <div
                role="group"
                aria-label="Clarification options"
                className="flex flex-wrap gap-2 pt-1"
              >
                {clarification.options.map((option) => (
                  <button
                    key={option}
                    type="button"
                    disabled={!optionsEnabled}
                    onClick={() => onSelectClarificationOption?.(option)}
                    className="inline-flex items-center rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-3 py-1.5 text-left text-xs font-medium text-[var(--text-primary)] cursor-pointer transition-[background-color,border-color,opacity] duration-150 hover:border-[var(--accent)] hover:bg-[var(--bg-card)] disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
                  >
                    {option}
                  </button>
                ))}
              </div>
            )}
          </div>
        ) : (
          <div className="space-y-2.5">
            {(outcome === 'partial' || outcome === 'conflicting') && (
              <div className="flex flex-wrap items-center gap-2">
                {outcome === 'partial' && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-[rgba(245,166,35,0.35)] bg-[rgba(245,166,35,0.1)] px-2.5 py-0.5 text-[11px] font-medium text-[#f5a623]">
                    Partial answer
                  </span>
                )}
                {outcome === 'conflicting' && (
                  <span className="inline-flex items-center gap-1 rounded-full border border-[rgba(124,166,248,0.35)] bg-[rgba(124,166,248,0.1)] px-2.5 py-0.5 text-[11px] font-medium text-[var(--accent-ring,#7CA6F8)]">
                    Conflicting sources
                  </span>
                )}
              </div>
            )}

            <RichContent content={message.content} />

            {missingInformation.length > 0 && (
              <div
                data-testid="missing-information-callout"
                className="rounded-xl border border-[rgba(245,166,35,0.3)] bg-[rgba(245,166,35,0.08)] px-3.5 py-2.5 text-xs space-y-1.5"
              >
                <div className="flex items-center gap-1.5 font-medium text-[var(--text-primary)]">
                  <AlertTriangle
                    className="w-3.5 h-3.5 text-[#f5a623] shrink-0"
                    strokeWidth={2}
                    aria-hidden="true"
                  />
                  <span>Missing from saved knowledge</span>
                </div>
                <ul className="list-disc pl-4 space-y-0.5 text-[var(--text-secondary)]">
                  {missingInformation.map((gap, idx) => (
                    <li key={`${idx}-${gap.slice(0, 24)}`} className="select-text">
                      {gap}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {conflicts.length > 0 && (
              <div
                data-testid="source-disagreements-callout"
                className="rounded-xl border border-[rgba(124,166,248,0.3)] bg-[rgba(124,166,248,0.08)] px-3.5 py-2.5 text-xs space-y-1.5"
              >
                <div className="flex items-center gap-1.5 font-medium text-[var(--text-primary)]">
                  <Scale
                    className="w-3.5 h-3.5 text-[var(--accent-ring,#7CA6F8)] shrink-0"
                    strokeWidth={2}
                    aria-hidden="true"
                  />
                  <span>Source disagreements</span>
                </div>
                <ul className="list-disc pl-4 space-y-0.5 text-[var(--text-secondary)]">
                  {conflicts.map((conflict, idx) => (
                    <li key={`${idx}-${conflict.slice(0, 24)}`} className="select-text">
                      {conflict}
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {snapshotDisclaimer && (
              <p className="text-[11px] leading-4 text-[var(--text-muted)] select-text">
                {snapshotDisclaimer}
              </p>
            )}
          </div>
        )}

        {/* Citations Tray */}
        {message.citations && message.citations.length > 0 && (
          <CitationCardsTray citations={message.citations} />
        )}
      </div>
    </div>
  );
}

export default ChatMessage;
