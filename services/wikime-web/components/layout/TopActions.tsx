'use client';

import React from 'react';
import { Plus, Glasses } from 'lucide-react';
import { toast } from 'sonner';
import * as Tooltip from '@radix-ui/react-tooltip';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';

export function TopActions() {
  const isIncognitoMode = useUIStore((s) => s.isIncognitoMode);
  const toggleIncognitoMode = useUIStore((s) => s.toggleIncognitoMode);

  const handleQuickCaptureClick = () => {
    useUIStore.getState().setQuickCaptureOpen(true);
  };

  const handleIncognitoClick = () => {
    toggleIncognitoMode();
    const nextState = !isIncognitoMode;
    if (nextState) {
      toast('Private browsing active', {
        description: 'New turns and queries are excluded from persistent memory indexing.',
      });
    } else {
      toast('Standard browsing restored', {
        description: 'Interactions and discoveries are saved to your recall index.',
      });
    }
  };

  return (
    <div className="flex items-center gap-2 select-none">
      {/* Quick Capture Trigger */}
      <button
        type="button"
        onClick={handleQuickCaptureClick}
        aria-label="Quick capture"
        className="h-8 px-3 rounded-lg bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] hover:border-[var(--border-strong)] flex items-center gap-2 cursor-pointer transition-[color,background-color,border-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
      >
        <Plus className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} aria-hidden="true" />
        <span>Quick capture</span>
        <kbd className="hidden sm:inline-flex items-center px-2 py-1 rounded bg-[var(--bg-card)] border border-[var(--border-hairline)] font-mono text-xs leading-none text-[var(--text-muted)]">
          ⌘⇧K
        </kbd>
      </button>

      {/* Private Mode / Incognito Control */}
      <Tooltip.Provider delayDuration={150}>
        <Tooltip.Root>
          <Tooltip.Trigger asChild>
            <button
              type="button"
              onClick={handleIncognitoClick}
              aria-label="Toggle Incognito Mode"
              aria-pressed={isIncognitoMode}
              className={cn(
                'h-8 px-3 rounded-lg border flex items-center gap-2 text-xs font-medium cursor-pointer transition-[color,background-color,border-color] ease-[cubic-bezier(0.22,1,0.36,1)] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
                isIncognitoMode
                  ? 'bg-[var(--accent-soft)] text-[var(--accent-ring)] border-[var(--accent-border)]'
                  : 'bg-transparent border-transparent text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)]',
              )}
            >
              <Glasses className="w-4 h-4" strokeWidth={1.5} aria-hidden="true" />
              <span className="hidden sm:inline">Private mode</span>
            </button>
          </Tooltip.Trigger>
          <Tooltip.Portal>
            <Tooltip.Content
              side="bottom"
              sideOffset={8}
              className="z-50 rounded-lg bg-[var(--bg-card)] px-3 py-2 text-xs text-[var(--text-primary)] border border-[var(--border-strong)] animate-in fade-in-0 zoom-in-95 duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:animate-none"
            >
              {isIncognitoMode ? 'Private browsing active' : 'Turn on private browsing'}
              <Tooltip.Arrow className="fill-[var(--bg-card)]" />
            </Tooltip.Content>
          </Tooltip.Portal>
        </Tooltip.Root>
      </Tooltip.Provider>
    </div>
  );
}

export default TopActions;
