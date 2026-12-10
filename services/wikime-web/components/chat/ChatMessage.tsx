'use client';

import React from 'react';
import { AlertCircle } from 'lucide-react';
import { ChatMessageDTO } from '@/lib/dtos';
import { RichContent } from '../typography/RichContent';
import { CitationCardsTray } from './CitationCardsTray';
import { WikiMeAvatar } from './StreamingMessage';

export interface ChatMessageProps {
  message: ChatMessageDTO;
  className?: string;
}

export function ChatMessage({ message, className = '' }: ChatMessageProps) {
  const isUser = message.role === 'user';
  const isError = message.status === 'error';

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
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" strokeWidth={1.5} aria-hidden="true" />
            <span>{message.content}</span>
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
