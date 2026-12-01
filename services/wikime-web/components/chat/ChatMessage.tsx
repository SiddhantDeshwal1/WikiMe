'use client';

import React from 'react';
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

  if (isUser) {
    return (
      <div className={`flex justify-end w-full ${className}`}>
        {/* User Message: Right-aligned pill */}
        <div
          className="max-w-[85%] md:max-w-[70%] bg-[#1B1B1B] border border-[#292929] text-[#EDEDED] rounded-[18px_18px_4px_18px] px-[18px] py-[12px] text-[15px] leading-relaxed shadow-sm break-words whitespace-pre-wrap select-text"
        >
          {message.content}
        </div>
      </div>
    );
  }

  // Assistant Message: Left-aligned with WikiMe icon on left
  return (
    <div className={`flex items-start gap-3 w-full max-w-[880px] bg-transparent ${className}`}>
      {/* WikiMe Avatar (24px) on left */}
      <div className="pt-1">
        <WikiMeAvatar size={24} />
      </div>

      {/* Assistant Content Container */}
      <div className="flex-1 min-w-0">
        <RichContent content={message.content} />

        {/* Citations Tray */}
        {message.citations && message.citations.length > 0 && (
          <CitationCardsTray citations={message.citations} />
        )}
      </div>
    </div>
  );
}

export default ChatMessage;
