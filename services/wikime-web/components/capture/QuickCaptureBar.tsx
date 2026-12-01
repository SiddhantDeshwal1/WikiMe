'use client';

import React, { useState, useEffect, useRef, useCallback } from 'react';
import { Link2, FileText, Sparkles, X, CornerDownLeft, Command } from 'lucide-react';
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
 * Specifications:
 * - Accessible globally via keyboard shortcut (Cmd/Ctrl + Shift + K or Cmd/Ctrl + K)
 *   or floating omnibar trigger.
 * - When open: sleek floating pill modal at top of screen (width 620px).
 * - Background #111111, border 1px solid #292929, border-radius 14px, padding 14px 20px.
 * - Input: "Paste link or type a quick thought..."
 * - Auto-detects URL vs text: displays badge "URL" or "Note".
 * - ON SUBMIT (Enter):
 *   - < 200ms instantaneous feedback: sonner.success("Saved! Will be searchable shortly.")
 *   - Input resets immediately and closes
 *   - Asynchronously dispatches mutation via useQuickCapture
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

  // Global keyboard shortcut listener: Cmd/Ctrl + Shift + K (or Cmd/Ctrl + K)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      // Avoid intercepting inside textareas or inputs if it's just regular typing
      const isCmdOrCtrl = e.metaKey || e.ctrlKey;

      // Cmd/Ctrl + Shift + K (strict requirement)
      if (isCmdOrCtrl && e.shiftKey && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setIsOpen(!isOpen);
        return;
      }

      // Close on Escape when open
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

    // Instantaneous feedback (< 200ms)
    toast.success('Saved! Will be searchable shortly.');

    const capturedText = trimmed;

    // Reset input immediately and close modal synchronously (< 1ms)
    setValue('');
    setIsOpen(false);

    // Asynchronously dispatch mutation
    capture(capturedText);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  return (
    <>
      {/* Floating Trigger Pill (Visible when closed for easy mouse/touch discovery) */}
      {!isOpen && (
        <button
          type="button"
          onClick={() => setIsOpen(true)}
          className={cn(
            'fixed bottom-4 right-4 sm:bottom-6 sm:right-6 z-40 flex items-center gap-2 sm:gap-2.5 px-3.5 py-2 text-xs font-medium',
            'bg-[#111111] hover:bg-[#181818] text-[#B4B4B4] hover:text-[#EDEDED]',
            'border border-[#292929] hover:border-[#383838] rounded-full shadow-lg shadow-black/60',
            'transition-all duration-150 group cursor-pointer',
            className,
          )}
          title="Quick Capture (Cmd/Ctrl + Shift + K)"
          aria-label="Open Quick Capture Bar"
        >
          <Sparkles className="w-3.5 h-3.5 text-[#63A8F8] transition-transform group-hover:scale-110" />
          <span>Quick Capture</span>
          <span className="hidden sm:flex items-center gap-0.5 text-[10px] font-mono bg-[#1C1C1C] text-[#888888] px-1.5 py-0.5 rounded border border-[#2A2A2A]">
            <Command className="w-2.5 h-2.5" />
            <span>⇧K</span>
          </span>
        </button>
      )}

      {/* Floating Pill Modal Dialog */}
      {isOpen && (
        <div className="fixed inset-0 z-50 flex justify-center items-start pt-14 px-4 sm:px-6">
          {/* Backdrop */}
          <div
            className="fixed inset-0 bg-black/65 backdrop-blur-[2px] transition-opacity animate-in fade-in duration-150"
            onClick={() => setIsOpen(false)}
            aria-hidden="true"
          />

          {/* Modal Container: 620px width, #111111 bg, 1px solid #292929 border, 14px rounded, 14px 20px padding */}
          <div
            role="dialog"
            aria-modal="true"
            aria-label="Quick Capture Bar"
            className={cn(
              'relative z-50 w-full max-w-[620px] rounded-[14px] bg-[#111111]',
              'border border-[#292929] shadow-2xl shadow-black/90 p-[14px_20px]',
              'animate-in fade-in zoom-in-95 duration-150 focus:outline-none',
            )}
          >
            <form onSubmit={handleSubmit} className="flex items-center gap-3">
              {/* Context Icon or Auto-detected Badge */}
              <div className="flex-shrink-0 flex items-center">
                {isUrl ? (
                  <span
                    className={cn(
                      'inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md text-[11px] font-mono font-medium',
                      'bg-[#63A8F8]/15 text-[#63A8F8] border border-[#63A8F8]/30 transition-all duration-150',
                    )}
                  >
                    <Link2 className="w-3 h-3" />
                    <span>URL</span>
                  </span>
                ) : isNote ? (
                  <span
                    className={cn(
                      'inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md text-[11px] font-mono font-medium',
                      'bg-[#222222] text-[#EDEDED] border border-[#333333] transition-all duration-150',
                    )}
                  >
                    <FileText className="w-3 h-3 text-[#A6A6A6]" />
                    <span>Note</span>
                  </span>
                ) : (
                  <Sparkles className="w-4 h-4 text-[#63A8F8]" />
                )}
              </div>

              {/* Input field */}
              <input
                ref={inputRef}
                type="text"
                value={value}
                onChange={(e) => setValue(e.target.value)}
                onKeyDown={handleKeyDown}
                placeholder="Paste link or type a quick thought..."
                className={cn(
                  'flex-1 bg-transparent text-[14px] leading-relaxed text-[#EDEDED]',
                  'placeholder:text-[#666666] outline-none border-none ring-0 focus:ring-0',
                  'selection:bg-[#63A8F8]/30 selection:text-white',
                )}
                autoComplete="off"
                spellCheck="false"
              />

              {/* Actions & Hints */}
              <div className="flex-shrink-0 flex items-center gap-2">
                {trimmed.length > 0 && (
                  <button
                    type="submit"
                    disabled={isPending}
                    className={cn(
                      'flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-medium',
                      'bg-[#1F1F1F] hover:bg-[#282828] text-[#EDEDED] border border-[#333333]',
                      'transition-colors cursor-pointer active:scale-95',
                    )}
                    title="Press Enter to Save"
                  >
                    <span>Save</span>
                    <CornerDownLeft className="w-3 h-3 text-[#888888]" />
                  </button>
                )}

                {/* Close Button */}
                <button
                  type="button"
                  onClick={() => setIsOpen(false)}
                  className="p-1 rounded-md text-[#777777] hover:text-[#EDEDED] hover:bg-[#1C1C1C] transition-colors"
                  aria-label="Close Quick Capture"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </form>

            {/* Subtle shortcut footer guide & MVP preview indicator */}
            <div className="mt-2.5 pt-2 border-t border-[#1C1C1C] flex flex-wrap items-center justify-between gap-2 text-[11px] text-[#666666]">
              <span className="flex flex-wrap items-center gap-1.5">
                <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-[#181818] border border-[#262626] font-mono text-[10px] text-[#888888]">
                  <span className="w-1.5 h-1.5 rounded-full bg-[#63A8F8]/80" aria-hidden="true" />
                  MVP Preview
                </span>
                <span>
                  Links &amp; notes preview locally; backend indexing is deferred in this release.
                </span>
              </span>
              <span className="font-mono text-[10px] text-[#777777] shrink-0">Esc to dismiss</span>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
