'use client';

import React from 'react';
import { CitationItemDTO } from '@/lib/dtos';
import { RichContent } from '../typography/RichContent';
import { CitationCardsTray } from './CitationCardsTray';

export interface StreamingMessageProps {
  content?: string;
  citations?: CitationItemDTO[];
  className?: string;
}

export function WikiMeAvatar({ size = 24 }: { size?: number }) {
  return (
    <div
      style={{ width: size, height: size }}
      className="shrink-0 rounded-md bg-[#1B1B1B] border border-[#292929] flex items-center justify-center text-[#EDEDED] shadow-sm select-none"
      title="WikiMe"
      aria-label="WikiMe AI Avatar"
    >
      <svg
        width={size * 0.65}
        height={size * 0.65}
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="2.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      >
        <path d="M4 4h4l4 12 4-12h4v16h-3.5V9.5L13.5 20h-3L7.5 9.5V20H4z" />
      </svg>
    </div>
  );
}

export function StreamingMessage({
  content = '',
  citations = [],
  className = '',
}: StreamingMessageProps) {
  return (
    <div className={`flex items-start gap-3 w-full max-w-[880px] bg-transparent ${className}`}>
      {/* 24px WikiMe avatar icon on left */}
      <div className="pt-1">
        <WikiMeAvatar size={24} />
      </div>

      {/* Response content with blinking cursor */}
      <div className="flex-1 min-w-0">
        {content.trim() ? (
          <div>
            <RichContent content={content} />
            <span
              className="inline-block font-mono text-[#63A8F8] font-bold text-base leading-none animate-pulse select-none"
              aria-label="streaming cursor"
            >
              |
            </span>
          </div>
        ) : (
          <div className="flex items-center gap-2 py-1 text-sm text-[#A6A6A6]">
            <span className="inline-block w-2 h-2 rounded-full bg-[#63A8F8] animate-ping" />
            <span className="font-mono text-xs text-[#A6A6A6]">Thinking</span>
            <span className="inline-block font-mono text-[#63A8F8] font-bold animate-pulse">|</span>
          </div>
        )}

        {/* Collapsible citations tray if citations arrived during stream */}
        {citations && citations.length > 0 && (
          <CitationCardsTray citations={citations} />
        )}
      </div>
    </div>
  );
}

export default StreamingMessage;
