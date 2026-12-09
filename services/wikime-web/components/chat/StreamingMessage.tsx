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
  const isDefaultSize = size === 24;
  return (
    <div
      style={isDefaultSize ? undefined : { width: size, height: size }}
      className={`${
        isDefaultSize ? 'w-6 h-6' : ''
      } shrink-0 rounded-lg bg-[var(--bg-raised)] border border-[var(--border-hairline)] flex items-center justify-center text-[var(--text-primary)] select-none`}
      title="WikiMe"
      aria-label="WikiMe AI Avatar"
    >
      <WikiMeMark size={isDefaultSize ? 16 : Math.round(size * 0.65)} />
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
      <div className="pt-1 shrink-0">
        <WikiMeAvatar size={24} />
      </div>

      {/* Response content with static archival cursor */}
      <div className="flex-1 min-w-0">
        {content.trim() ? (
          <div>
            <RichContent content={content} />
            <span
              className="inline-block w-[2px] h-4 bg-[var(--accent)] align-text-bottom ml-1 select-none"
              aria-label="streaming cursor"
            />
          </div>
        ) : (
          <div className="flex items-center gap-2 py-1 text-xs font-mono text-[var(--text-muted)]">
            <span className="inline-block w-[2px] h-3 bg-[var(--accent)]" aria-hidden="true" />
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
