'use client';

import React, { useRef, useState } from 'react';
import { Brain, ArrowUp } from 'lucide-react';
import { useUIStore } from '@/stores/uiStore';

export interface ChatComposerProps {
  onSubmit?: (query: string) => void;
  className?: string;
  autoFocus?: boolean;
}

export function ChatComposer({ onSubmit, className = '', autoFocus = false }: ChatComposerProps) {
  const [query, setQuery] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);

  const isThinkModeActive = useUIStore((state) => state.isThinkModeActive);
  const toggleThinkMode = useUIStore((state) => state.toggleThinkMode);

  const handleFormSubmit = (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const trimmed = query.trim();
    if (!trimmed) return;
    if (onSubmit) {
      onSubmit(trimmed);
    }
    setQuery('');
  };

  const hasQuery = query.trim().length > 0;

  return (
    <form
      onSubmit={handleFormSubmit}
      className={`w-full max-w-[760px] mx-auto bg-[var(--bg-card)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)] focus-within:border-[var(--accent-border)] rounded-2xl p-2 transition-[border-color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none ${className}`}
    >
      {/* Prompt Input Row */}
      <div className="flex items-center">
        <input
          ref={inputRef}
          type="text"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          autoFocus={autoFocus}
          placeholder="Ask your saved memories"
          aria-label="Ask your saved memories"
          className="w-full min-w-0 bg-transparent border-0 px-3 py-2 text-[15px] leading-6 text-[var(--text-primary)] placeholder:text-[var(--text-muted)] font-sans selection:bg-[var(--accent-soft)] focus:outline-none focus:ring-0"
        />
      </div>

      {/* Bottom Action Bar */}
      <div className="mt-2 pt-2 border-t border-[var(--border-hairline)] flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          {/* Think Toggle */}
          <button
            type="button"
            onClick={toggleThinkMode}
            aria-label="Toggle think mode"
            aria-pressed={isThinkModeActive}
            className={`inline-flex items-center gap-2 h-8 px-3 rounded-lg border text-xs font-medium cursor-pointer select-none transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] ${
              isThinkModeActive
                ? 'bg-[var(--accent-soft)] text-[var(--accent-ring)] border-[var(--accent-border)]'
                : 'border-transparent text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)]'
            }`}
          >
            <Brain className="w-4 h-4 shrink-0" strokeWidth={1.5} aria-hidden="true" />
            <span>Think</span>
          </button>
        </div>

        {/* Send Submit Button */}
        <button
          type="submit"
          disabled={!hasQuery}
          aria-label="Send message"
          className="inline-flex items-center gap-2 h-8 px-3 rounded-lg bg-[var(--btn-primary-bg,#EDEDED)] hover:bg-[var(--btn-primary-hover,#FFFFFF)] disabled:hover:bg-[var(--btn-primary-bg,#EDEDED)] text-[var(--btn-primary-ink,#141415)] shadow-[inset_0_1px_0_rgba(255,255,255,0.22)] disabled:opacity-40 disabled:cursor-not-allowed font-medium text-xs cursor-pointer transition-[color,background-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
        >
          <ArrowUp className="w-4 h-4 shrink-0" strokeWidth={1.5} aria-hidden="true" />
          <span>Send</span>
        </button>
      </div>
    </form>
  );
}

export default ChatComposer;
