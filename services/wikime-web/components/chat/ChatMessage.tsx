'use client';

import React from 'react';
import { AlertCircle, HelpCircle } from 'lucide-react';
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

export function ChatMessage({
  message,
  className = '',
  onSelectClarificationOption,
  canSelectClarificationOptions = true,
  isStreaming = false,
}: ChatMessageProps) {
  const isUser = message.role === 'user';
  const isError = message.status === 'error';
  const clarification = extractClarification(message);
  const optionsEnabled = canSelectClarificationOptions && !isStreaming;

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
            className="flex items-start gap-2 rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] px-3 py-2.5 text-sm text-[var(--semantic-negative-text,#ff8a8d)]"
          >
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" strokeWidth={2} aria-hidden="true" />
            <span>{message.content}</span>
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
          <RichContent content={message.content} />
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
