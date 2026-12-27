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

const PIN_THRESHOLD_PX = 120;

function findScrollableAncestor(el: HTMLElement | null): HTMLElement | null {
  let current = el?.parentElement ?? null;
  while (current) {
    const overflowY = window.getComputedStyle(current).overflowY;
    if (overflowY === 'auto' || overflowY === 'scroll') {
      return current;
    }
    current = current.parentElement;
  }
  return null;
}

function isNearBottom(el: HTMLElement): boolean {
  return el.scrollHeight - el.scrollTop - el.clientHeight < PIN_THRESHOLD_PX;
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
  const scrollParentRef = useRef<HTMLElement | null>(null);
  const isPinnedRef = useRef(true);
  const rafIdRef = useRef<number | null>(null);
  const prevMessageCountRef = useRef(0);

  useElasticOverscroll(containerRef);

  // Track nearest scrollable ancestor and whether the viewport is pinned near bottom
  useEffect(() => {
    const scrollParent = findScrollableAncestor(containerRef.current);
    scrollParentRef.current = scrollParent;
    if (!scrollParent) {
      isPinnedRef.current = true;
      return;
    }

    isPinnedRef.current = isNearBottom(scrollParent);
    const handleScroll = () => {
      isPinnedRef.current = isNearBottom(scrollParent);
    };
    scrollParent.addEventListener('scroll', handleScroll, { passive: true });
    return () => {
      scrollParent.removeEventListener('scroll', handleScroll);
      if (rafIdRef.current !== null) {
        cancelAnimationFrame(rafIdRef.current);
        rafIdRef.current = null;
      }
    };
  }, []);

  // Scroll smoothly once when message count changes or a stream error appears
  const lastMessageRole = activeMessages[activeMessages.length - 1]?.role;
  useEffect(() => {
    const grew = activeMessages.length > prevMessageCountRef.current;
    prevMessageCountRef.current = activeMessages.length;
    const userJustSent = grew && lastMessageRole === 'user';

    if (!isPinnedRef.current && !userJustSent) {
      return;
    }
    if (userJustSent) {
      isPinnedRef.current = true;
    }

    const prefersReducedMotion =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    const behavior: ScrollBehavior = prefersReducedMotion ? 'auto' : 'smooth';
    const scrollParent = scrollParentRef.current;
    if (scrollParent) {
      if (typeof scrollParent.scrollTo === 'function') {
        scrollParent.scrollTo({ top: scrollParent.scrollHeight, behavior });
      } else {
        scrollParent.scrollTop = scrollParent.scrollHeight;
      }
    } else {
      bottomAnchorRef.current?.scrollIntoView?.({ behavior });
    }
  }, [activeMessages.length, lastMessageRole, streamError]);

  // Coalesce streaming buffer scroll updates to one animation frame without smooth animation
  useEffect(() => {
    if (!activeIsStreaming || !activeStreamBuffer || !isPinnedRef.current) {
      return;
    }
    const scrollParent = scrollParentRef.current;
    if (!scrollParent) {
      bottomAnchorRef.current?.scrollIntoView?.({ behavior: 'auto' });
      return;
    }
    if (rafIdRef.current !== null) {
      return;
    }
    rafIdRef.current = requestAnimationFrame(() => {
      rafIdRef.current = null;
      if (isPinnedRef.current) {
        scrollParent.scrollTop = scrollParent.scrollHeight;
      }
    });
  }, [activeIsStreaming, activeStreamBuffer]);

  return (
    <div ref={containerRef} className={`w-full px-4 sm:px-6 pt-6 pb-8 ${className}`}>
      <div className="w-full max-w-[760px] mx-auto space-y-6" role="log" aria-live="polite">
        {/* Historical conversational turns */}
        {activeMessages.map((msg, idx) => {
          const isLastMessage = idx === activeMessages.length - 1;
          return (
            <ChatMessage
              key={msg.client_request_id ?? msg.id}
              message={msg}
              isStreaming={isLastMessage ? activeIsStreaming : false}
              canSelectClarificationOptions={isLastMessage && !activeIsStreaming}
              onSelectClarificationOption={onSelectClarificationOption}
              onRetryMessage={onRetryMessage}
            />
          );
        })}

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
