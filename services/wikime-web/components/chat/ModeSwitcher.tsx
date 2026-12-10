'use client';

import React, { useRef } from 'react';
import { useUIStore, type ComposerMode } from '@/stores/uiStore';
import { cn } from '@/lib/utils';

const MODES: { value: ComposerMode; label: string }[] = [
  { value: 'chat', label: 'Chat' },
  { value: 'upload', label: 'Upload' },
];

export function ModeSwitcher({ className }: { className?: string }) {
  const rawComposerMode = useUIStore((s) => s.composerMode);
  const setComposerMode = useUIStore((s) => s.setComposerMode);
  const tabRefs = useRef<(HTMLButtonElement | null)[]>([]);

  // Gracefully normalize legacy persisted `'capture'` mode to `'upload'`
  const composerMode: ComposerMode =
    (rawComposerMode as string) === 'capture' ? 'upload' : rawComposerMode;

  const handleKeyDown = (e: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
    let nextIndex: number | null = null;
    if (e.key === 'ArrowRight') nextIndex = (index + 1) % MODES.length;
    else if (e.key === 'ArrowLeft') nextIndex = (index - 1 + MODES.length) % MODES.length;
    else if (e.key === 'Home') nextIndex = 0;
    else if (e.key === 'End') nextIndex = MODES.length - 1;
    if (nextIndex === null) return;
    e.preventDefault();
    setComposerMode(MODES[nextIndex].value);
    tabRefs.current[nextIndex]?.focus();
  };

  return (
    <div
      role="tablist"
      aria-label="Composer mode"
      className={cn('flex items-center gap-1', className)}
    >
      {MODES.map((mode, index) => {
        const isActive = composerMode === mode.value;
        return (
          <button
            key={mode.value}
            ref={(el) => {
              tabRefs.current[index] = el;
            }}
            type="button"
            role="tab"
            aria-selected={isActive}
            tabIndex={isActive ? 0 : -1}
            onClick={() => setComposerMode(mode.value)}
            onKeyDown={(e) => handleKeyDown(e, index)}
            className={cn(
              'h-8 px-4 rounded-full border text-[14px] cursor-pointer transition-[color,background-color,border-color] duration-150 motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
              isActive
                ? 'bg-[var(--gx-mode-pill)] border-[var(--gx-pill-border)] text-[var(--gx-text)] font-medium'
                : 'border-transparent text-[var(--gx-mode-muted)] hover:text-[var(--gx-text)]',
            )}
          >
            {mode.label}
          </button>
        );
      })}
    </div>
  );
}

export default ModeSwitcher;
