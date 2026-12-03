'use client';

import React from 'react';
import { CitationItemDTO } from '@/lib/dtos';
import { WikiMeMark } from '@/components/brand/WikiMeMark';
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
      className="shrink-0 rounded-lg bg-[#232325] border border-[#EDEDED]/[0.08] flex items-center justify-center text-[#EDEDED] select-none"
      title="WikiMe"
      aria-label="WikiMe AI Avatar"
    >
      <WikiMeMark size={Math.round(size * 0.65)} />
    </div>
  );
}

export function StreamingMessage({
  content = '',
  citations = [],
  className = '',
}: StreamingMessageProps) {
  return (
    <div className={`flex items-start gap-3 w-full max-w-[760px] bg-transparent ${className}`}>
      {/* 24px WikiMe avatar icon on left */}
      <div className="pt-1">
        <WikiMeAvatar size={24} />
      </div>

      {/* Response content with static archival cursor */}
      <div className="flex-1 min-w-0">
        {content.trim() ? (
          <div>
            <RichContent content={content} />
            <span
              className="inline-block w-[2px] h-[1em] bg-[#E09F3E] align-text-bottom ml-1 select-none"
              aria-label="streaming cursor"
            />
          </div>
        ) : (
          <div className="flex items-center gap-2 py-1 text-xs font-mono text-[#85858B]">
            <span className="inline-block w-1.5 h-1.5 rounded-full bg-[#E09F3E]" />
            <span>Retrieving sources</span>
          </div>
        )}

        {/* Collapsible citations tray if citations arrived during stream */}
        {citations && citations.length > 0 && <CitationCardsTray citations={citations} />}
      </div>
    </div>
  );
}

export default StreamingMessage;
