'use client';

import React, { useEffect, useRef } from 'react';
import { ChatMessageDTO, CitationItemDTO } from '@/lib/dtos';
import { useChatStore } from '@/stores/chatStore';
import { ChatMessage } from './ChatMessage';
import { StreamingMessage } from './StreamingMessage';

export interface ChatMessageListProps {
  messages?: ChatMessageDTO[];
  isStreaming?: boolean;
  streamBuffer?: string;
  citations?: CitationItemDTO[];
  className?: string;
}

export function ChatMessageList({
  messages,
  isStreaming,
  streamBuffer,
  citations,
  className = '',
}: ChatMessageListProps) {
  // Read state from Zustand store as standard fallback
  const storeMessages = useChatStore((s) => s.messages);
  const storeIsStreaming = useChatStore((s) => s.isStreaming);
  const storeStreamBuffer = useChatStore((s) => s.streamBuffer);
  const storeCitations = useChatStore((s) => s.citations);

  const activeMessages = messages ?? storeMessages;
  const activeIsStreaming = isStreaming ?? storeIsStreaming;
  const activeStreamBuffer = streamBuffer ?? storeStreamBuffer;
  const activeCitations = citations ?? storeCitations;

  const bottomAnchorRef = useRef<HTMLDivElement>(null);

  // Pin scroll to bottom on message list updates or streaming token chunks
  useEffect(() => {
    const prefersReducedMotion =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    bottomAnchorRef.current?.scrollIntoView({
      behavior: prefersReducedMotion ? 'auto' : 'smooth',
    });
  }, [activeMessages.length, activeIsStreaming, activeStreamBuffer]);

  return (
    <div className={`w-full px-4 sm:px-6 pt-6 pb-8 ${className}`}>
      <div className="w-full max-w-[760px] mx-auto space-y-6" role="log" aria-live="polite">
        {/* Historical conversational turns */}
        {activeMessages.map((msg) => (
          <ChatMessage key={msg.id} message={msg} />
        ))}

        {/* In-flight streaming message with 2px archival cursor */}
        {activeIsStreaming && (
          <StreamingMessage content={activeStreamBuffer} citations={activeCitations} />
        )}

        {/* Anchor for auto-scroll pinning */}
        <div ref={bottomAnchorRef} className="h-px w-full" aria-hidden="true" />
      </div>
    </div>
  );
}

export default ChatMessageList;
