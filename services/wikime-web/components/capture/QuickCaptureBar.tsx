'use client';

import React, { useState, useEffect, useRef, useCallback } from 'react';
import { Link2, FileText, Plus, X, CornerDownLeft } from 'lucide-react';
import { toast } from 'sonner';
import { isValidUrl, cn } from '@/lib/utils';
import { useQuickCapture } from '@/hooks/useQuickCapture';
import { useUIStore } from '@/stores/uiStore';

export interface QuickCaptureBarProps {
  /** Optional override for controlled visibility */
  isOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  className?: string;
}

/**
 * QuickCaptureBar - Global Sub-Second Capture Omnibar
 *
 * Accessible globally via keyboard shortcut (Cmd/Ctrl + Shift + K)
 * or TopActions quick capture trigger.
 */
export function QuickCaptureBar({
  isOpen: controlledIsOpen,
  onOpenChange,
  className,
}: QuickCaptureBarProps) {
  const [value, setValue] = useState('');
  const inputRef = useRef<HTMLInputElement>(null);

  const storeIsOpen = useUIStore((s) => s.isQuickCaptureOpen);
  const setStoreIsOpen = useUIStore((s) => s.setQuickCaptureOpen);

  const isControlled = controlledIsOpen !== undefined;
  const isOpen = isControlled ? controlledIsOpen : storeIsOpen;

  const setIsOpen = useCallback(
    (open: boolean) => {
      if (isControlled) {
        onOpenChange?.(open);
      } else {
        setStoreIsOpen(open);
      }
    },
    [isControlled, onOpenChange, setStoreIsOpen],
  );

  const { capture, isPending } = useQuickCapture();

  // Global keyboard shortcut listener: Cmd/Ctrl + Shift + K
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const isCmdOrCtrl = e.metaKey || e.ctrlKey;

      if (isCmdOrCtrl && e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setIsOpen(!isOpen);
        return;
      }

      if (e.key === 'Escape' && isOpen) {
        e.preventDefault();
        setIsOpen(false);
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, setIsOpen]);

  // Autofocus input when modal opens
  useEffect(() => {
    if (isOpen) {
      const timer = setTimeout(() => {
        inputRef.current?.focus();
      }, 50);
      return () => clearTimeout(timer);
    } else {
      setValue('');
    }
  }, [isOpen]);

  const trimmed = value.trim();
  const isUrl = trimmed.length > 0 && isValidUrl(trimmed);
  const isNote = trimmed.length > 0 && !isUrl;

  const handleSubmit = (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!trimmed) return;

    toast.success('Saved to your memory queue');

    const capturedText = trimmed;

    setValue('');
    setIsOpen(false);

    capture(capturedText);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  if (!isOpen) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-center items-start pt-16 px-4 sm:px-6">
      {/* Backdrop */}
      <div
        className="fixed inset-0 bg-[var(--bg-rail)]/80 backdrop-blur-[2px] transition-opacity duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]"
        onClick={() => setIsOpen(false)}
        aria-hidden="true"
      />

      {/* Modal Container */}
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Quick Capture Bar"
        className={cn(
          'relative z-50 w-full max-w-[620px] rounded-2xl bg-[var(--bg-card)]',
          'border border-[var(--border-strong)] p-4 focus:outline-none',
          className,
        )}
      >
        <form onSubmit={handleSubmit} className="flex items-center gap-3">
          {/* Context Icon or Auto-detected Type Tag */}
          <div className="flex-shrink-0 flex items-center">
            {isUrl ? (
              <span
                className={cn(
                  'inline-flex items-center gap-1.5 rounded-md px-2 py-0.5 text-xs font-mono font-medium',
                  'bg-[var(--accent-soft)] text-[var(--accent-ring)] border border-[var(--accent-border)]',
                  'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
                )}
              >
                <Link2 className="w-4 h-4" strokeWidth={1.5} />
                <span>URL</span>
              </span>
            ) : isNote ? (
              <span
                className={cn(
                  'inline-flex items-center gap-1.5 rounded-md px-2 py-0.5 text-xs font-mono font-medium',
                  'bg-[var(--bg-raised)] text-[var(--text-secondary)] border border-[var(--border-hairline)]',
                  'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
                )}
              >
                <FileText className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
                <span>Note</span>
              </span>
            ) : (
              <Plus
                className="w-4 h-4 text-[var(--text-muted)]"
                strokeWidth={1.5}
                aria-hidden="true"
              />
            )}
          </div>

          {/* Input field */}
          <input
            ref={inputRef}
            type="text"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="Paste link or note"
            className={cn(
              'flex-1 bg-transparent text-sm leading-relaxed text-[var(--text-primary)]',
              'placeholder:text-[var(--text-muted)] outline-none border-none focus-visible:outline-none',
              'selection:bg-[var(--accent-soft)] selection:text-[var(--text-primary)]',
            )}
            autoComplete="off"
            spellCheck="false"
          />

          {/* Actions */}
          <div className="flex-shrink-0 flex items-center gap-2">
            {trimmed.length > 0 && (
              <button
                type="submit"
                disabled={isPending}
                className={cn(
                  'inline-flex items-center gap-1.5 bg-[var(--accent)] text-[var(--accent-ink)] hover:bg-[var(--accent-hover)]',
                  'rounded-lg px-3 py-1.5 text-xs font-medium',
                  'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
                  'cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] disabled:opacity-50',
                )}
                title="Save (Enter)"
              >
                <span>Save</span>
                <CornerDownLeft className="w-4 h-4" strokeWidth={1.5} />
              </button>
            )}

            <button
              type="button"
              onClick={() => setIsOpen(false)}
              className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
              aria-label="Close Quick Capture"
            >
              <X className="w-4 h-4" strokeWidth={1.5} />
            </button>
          </div>
        </form>

        {/* Shortcut Footer */}
        <div className="mt-3 pt-3 border-t border-[var(--border-hairline)] flex items-center justify-between gap-2 text-xs text-[var(--text-muted)]">
          <span>Paste a URL or write a note</span>
          <span className="inline-flex items-center gap-1.5 font-mono text-xs text-[var(--text-muted)] shrink-0">
            <kbd className="rounded px-1.5 py-0.5 bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--text-secondary)]">
              Esc
            </kbd>
            <span>to dismiss</span>
          </span>
        </div>
      </div>
    </div>
  );
}
