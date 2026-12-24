'use client';

import React, { useEffect, useRef } from 'react';
import { AlertCircle } from 'lucide-react';
import { ChatMessageDTO, ChatResponseMode, CitationItemDTO } from '@/lib/dtos';
import type { ThinkingStage } from '@/hooks/useChatStream';
import { useChatStore } from '@/stores/chatStore';
import { useElasticOverscroll } from '@/hooks/useElasticOverscroll';
import { ChatMessage } from './ChatMessage';
import { StreamingMessage } from './StreamingMessage';

export interface ChatMessageListProps {
  messages?: ChatMessageDTO[];
  isStreaming?: boolean;
  isPendingIntent?: boolean;
  showProgress?: boolean;
  responseMode?: ChatResponseMode | null;
  knowledgeStatus?: string | null;
  outsideNotes?: boolean;
  streamBuffer?: string;
  citations?: CitationItemDTO[];
  streamingStatus?: string | null;
  thinkingStage?: ThinkingStage | null;
  streamError?: string | null;
  authExpiredMessage?: string | null;
  onSelectClarificationOption?: (option: string) => void;
  onRetryMessage?: (message: ChatMessageDTO) => void;
  className?: string;
}

export function ChatMessageList({
  messages,
  isStreaming,
  isPendingIntent = false,
  showProgress,
  responseMode = null,
  knowledgeStatus = null,
  outsideNotes = false,
  streamBuffer,
  citations,
  streamingStatus = null,
  thinkingStage = null,
  streamError = null,
  authExpiredMessage,
  onSelectClarificationOption,
  onRetryMessage,
  className = '',
}: ChatMessageListProps) {
  // Read state from Zustand store as standard fallback
  const storeMessages = useChatStore((s) => s.messages);
  const storeIsStreaming = useChatStore((s) => s.isStreaming);
  const storeStreamBuffer = useChatStore((s) => s.streamBuffer);
  const storeCitations = useChatStore((s) => s.citations);
  const storeAuthExpiredMessage = useChatStore((s) => s.authExpiredMessage);

  const activeMessages = messages ?? storeMessages;
  const activeIsStreaming = isStreaming ?? storeIsStreaming;
  const activeStreamBuffer = streamBuffer ?? storeStreamBuffer;
  const activeCitations = citations ?? storeCitations;
  const activeAuthExpiredMessage = authExpiredMessage ?? storeAuthExpiredMessage;
  const hasInlineErrorMatchingStreamError = Boolean(
    streamError &&
    activeMessages.some(
      (msg) =>
        msg.role === 'user' && msg.delivery_state === 'failed' && msg.error_message === streamError,
    ),
  );

  const containerRef = useRef<HTMLDivElement>(null);
  const bottomAnchorRef = useRef<HTMLDivElement>(null);

  useElasticOverscroll(containerRef);

  // Pin scroll to bottom on message list updates, streaming chunks, or error banners
  useEffect(() => {
    const prefersReducedMotion =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    bottomAnchorRef.current?.scrollIntoView({
      behavior: prefersReducedMotion ? 'auto' : 'smooth',
    });
  }, [activeMessages.length, activeIsStreaming, activeStreamBuffer, streamError]);

  return (
    <div ref={containerRef} className={`w-full px-4 sm:px-6 pt-6 pb-8 ${className}`}>
      <div className="w-full max-w-[760px] mx-auto space-y-6" role="log" aria-live="polite">
        {/* Historical conversational turns */}
        {activeMessages.map((msg, idx) => (
          <ChatMessage
            key={msg.client_request_id ?? msg.id}
            message={msg}
            isStreaming={activeIsStreaming}
            canSelectClarificationOptions={idx === activeMessages.length - 1 && !activeIsStreaming}
            onSelectClarificationOption={onSelectClarificationOption}
            onRetryMessage={onRetryMessage}
          />
        ))}

        {/* In-flight streaming message */}
        {activeIsStreaming && (
          <StreamingMessage
            content={activeStreamBuffer}
            citations={activeCitations}
            isPendingIntent={isPendingIntent}
            showProgress={showProgress}
            responseMode={responseMode}
            knowledgeStatus={knowledgeStatus}
            outsideNotes={outsideNotes}
            streamingStatus={streamingStatus}
            thinkingStage={thinkingStage}
          />
        )}

        {/* Explicit session-expired feedback */}
        {activeAuthExpiredMessage && (
          <div
            role="alert"
            data-testid="auth-expired-banner"
            className="flex items-start gap-2.5 rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] px-4 py-3 text-sm text-[var(--semantic-negative-text,#ff8a8d)]"
          >
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" strokeWidth={2} aria-hidden="true" />
            <span>{activeAuthExpiredMessage}</span>
          </div>
        )}

        {/* Non-retry error banner when SSE/HTTP error occurs without an inline user-turn error */}
        {streamError &&
          !activeIsStreaming &&
          !activeAuthExpiredMessage &&
          !hasInlineErrorMatchingStreamError && (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] px-4 py-3 text-sm text-[var(--semantic-negative-text,#ff8a8d)]"
            >
              <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" strokeWidth={2} aria-hidden="true" />
              <span>{streamError}</span>
            </div>
          )}

        {/* Anchor for auto-scroll pinning */}
        <div ref={bottomAnchorRef} className="h-px w-full" aria-hidden="true" />
      </div>
    </div>
  );
}

export default ChatMessageList;
