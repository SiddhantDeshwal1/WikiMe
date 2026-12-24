'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { CornerDownLeft, FileText, Link2, Paperclip, Plus, X } from 'lucide-react';
import { toast } from 'sonner';
import { MotionDialog } from '@/components/motion/MotionDialog';
import { useQuickCapture } from '@/hooks/useQuickCapture';
import { formatFileSize, validateIngestFilesPartial } from '@/lib/commands';
import { INGEST_LIMITS } from '@/lib/constants';
import { cn, isValidUrl } from '@/lib/utils';
import { useUIStore } from '@/stores/uiStore';

export interface QuickCaptureBarProps {
  /** Optional override for controlled visibility */
  isOpen?: boolean;
  onOpenChange?: (open: boolean) => void;
  className?: string;
}

/**
 * QuickCaptureBar - Global Upload Omnibar
 *
 * Accessible globally via keyboard shortcut (Cmd/Ctrl + Shift + K)
 * or TopActions quick capture trigger. Routes directly through `useIngest`.
 */
export function QuickCaptureBar({
  isOpen: controlledIsOpen,
  onOpenChange,
  className,
}: QuickCaptureBarProps) {
  const [value, setValue] = useState('');
  const [attachedFiles, setAttachedFiles] = useState<File[]>([]);
  const [submitError, setSubmitError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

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
      setSubmitError(null);
      const timer = setTimeout(() => {
        inputRef.current?.focus();
      }, 50);
      return () => clearTimeout(timer);
    } else {
      setValue('');
      setAttachedFiles([]);
      setSubmitError(null);
    }
  }, [isOpen]);

  const trimmed = value.trim();
  const isUrl = trimmed.length > 0 && isValidUrl(trimmed);
  const isNote = trimmed.length > 0 && !isUrl;
  const canSubmit = trimmed.length > 0 || attachedFiles.length > 0;

  const handleAddFiles = (incoming: FileList | File[] | null) => {
    if (!incoming || incoming.length === 0) return;
    const result = validateIngestFilesPartial(Array.from(incoming), attachedFiles);
    if (result.rejected.length > 0) {
      const msg = result.rejected.map((item) => item.reason).join(' ');
      setSubmitError(msg);
      toast.error(msg);
    } else {
      setSubmitError(null);
    }
    if (result.accepted.length > 0) {
      setAttachedFiles(result.accepted);
    }
  };

  const handleRemoveFile = (index: number) => {
    setAttachedFiles((prev) => prev.filter((_, idx) => idx !== index));
    setSubmitError(null);
  };

  const handleSubmit = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!canSubmit || isPending) return;

    setSubmitError(null);
    const result = await capture(trimmed, attachedFiles);
    if (result) {
      setValue('');
      setAttachedFiles([]);
      setIsOpen(false);
    } else {
      setSubmitError('Upload failed. Your note and files were kept so you can retry.');
    }
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void handleSubmit();
    }
  };

  return (
    <MotionDialog open={isOpen} onOpenChange={setIsOpen} title="Quick Capture Bar">
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Quick Capture Bar"
        onDragOver={(e) => {
          if (e.dataTransfer?.types?.includes('Files')) {
            e.preventDefault();
          }
        }}
        onDrop={(e) => {
          if (e.dataTransfer?.files && e.dataTransfer.files.length > 0) {
            e.preventDefault();
            handleAddFiles(e.dataTransfer.files);
          }
        }}
        className={cn(
          'fixed left-1/2 top-16 -translate-x-1/2 z-50 w-[calc(100%-2rem)] max-w-[620px] rounded-2xl bg-[var(--bg-card)] font-sans',
          'border border-[var(--border-strong)] p-4 focus:outline-none',
          className,
        )}
      >
        <input
          ref={fileInputRef}
          type="file"
          multiple
          accept={INGEST_LIMITS.ACCEPT_ATTR}
          aria-label="Attach files to Quick Capture"
          className="hidden"
          onChange={(e) => {
            handleAddFiles(e.target.files);
            e.target.value = '';
          }}
        />

        <form
          onSubmit={(e) => {
            void handleSubmit(e);
          }}
          className="flex items-center gap-3"
        >
          {/* Context Icon or Auto-detected Type Tag */}
          <div className="flex-shrink-0 flex items-center">
            {isUrl ? (
              <span
                className={cn(
                  'inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-sans tabular-nums font-medium',
                  'bg-[var(--accent-soft)] text-[var(--accent-ring)] border border-[var(--accent-border)]',
                  'transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                )}
              >
                <Link2 className="w-4 h-4 text-current" strokeWidth={2} aria-hidden="true" />
                <span>URL</span>
              </span>
            ) : isNote ? (
              <span
                className={cn(
                  'inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs font-sans tabular-nums font-medium',
                  'bg-[var(--bg-raised)] text-[var(--text-secondary)] border border-[var(--border-hairline)]',
                  'transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                )}
              >
                <FileText
                  className="w-4 h-4 text-[var(--text-muted)]"
                  strokeWidth={2}
                  aria-hidden="true"
                />
                <span>Note</span>
              </span>
            ) : (
              <Plus
                className="w-4 h-4 text-[var(--text-muted)]"
                strokeWidth={2}
                aria-hidden="true"
              />
            )}
          </div>

          {/* Input field */}
          <input
            ref={inputRef}
            type="text"
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
              if (submitError) setSubmitError(null);
            }}
            onKeyDown={handleKeyDown}
            placeholder="Paste link or note"
            aria-label="Paste link or note"
            className={cn(
              'flex-1 min-w-0 bg-transparent text-sm leading-relaxed text-[var(--text-primary)]',
              'placeholder:text-[var(--text-muted)] outline-none border-none focus-visible:outline-none',
              'selection:bg-[var(--accent-soft)] selection:text-[var(--text-primary)]',
            )}
            autoComplete="off"
            spellCheck="false"
          />

          {/* Actions */}
          <div className="flex-shrink-0 flex items-center gap-2">
            <button
              type="button"
              disabled={isPending || attachedFiles.length >= INGEST_LIMITS.MAX_FILES}
              onClick={() => fileInputRef.current?.click()}
              aria-label="Attach files"
              title="Attach files"
              className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color] duration-150 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] disabled:opacity-40"
            >
              <Paperclip className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
            </button>

            {canSubmit && (
              <button
                type="submit"
                disabled={isPending}
                className={cn(
                  'inline-flex items-center gap-2 h-8 px-3 rounded-lg text-xs font-medium',
                  'bg-[var(--btn-primary-bg,#EDEDED)] hover:bg-[var(--btn-primary-hover,#FFFFFF)] text-[var(--btn-primary-ink,#141415)]',
                  'shadow-[inset_0_1px_0_rgba(255,255,255,0.22)]',
                  'transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  'cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] disabled:opacity-50',
                )}
                title="Upload (Enter)"
              >
                <span>{isPending ? 'Uploading...' : 'Upload'}</span>
                <CornerDownLeft
                  className="w-4 h-4 text-current"
                  strokeWidth={2}
                  aria-hidden="true"
                />
              </button>
            )}

            <button
              type="button"
              onClick={() => setIsOpen(false)}
              className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
              aria-label="Close Quick Capture"
            >
              <X className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
            </button>
          </div>
        </form>

        {attachedFiles.length > 0 && (
          <ul className="mt-3 flex flex-wrap gap-2" aria-label="Selected files">
            {attachedFiles.map((file, idx) => (
              <li
                key={`${file.name}-${file.size}-${file.lastModified}`}
                className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-2.5 py-1 text-xs text-[var(--text-primary)]"
              >
                <FileText className="w-3.5 h-3.5 text-[var(--text-muted)]" strokeWidth={2} />
                <span className="max-w-[160px] truncate">{file.name}</span>
                <span className="text-[11px] text-[var(--text-muted)] tabular-nums">
                  {formatFileSize(file.size)}
                </span>
                <button
                  type="button"
                  onClick={() => handleRemoveFile(idx)}
                  aria-label={`Remove ${file.name}`}
                  className="ml-0.5 text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <X className="w-3 h-3" strokeWidth={2} aria-hidden="true" />
                </button>
              </li>
            ))}
          </ul>
        )}

        {submitError && (
          <p role="alert" className="mt-2 text-xs text-[var(--semantic-negative-text,#ff8a8d)]">
            {submitError}
          </p>
        )}

        {/* Shortcut Footer */}
        <div className="mt-3 pt-3 border-t border-[var(--border-hairline)] flex items-center justify-between gap-2 text-xs text-[var(--text-muted)]">
          <span>Paste a URL, write a note, or attach files to review &amp; save</span>
          <span className="inline-flex items-center gap-2 font-sans tabular-nums text-xs text-[var(--text-muted)] shrink-0">
            <kbd className="rounded px-2 py-1 leading-none bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--text-secondary)]">
              Esc
            </kbd>
            <span>to dismiss</span>
          </span>
        </div>
      </div>
    </MotionDialog>
  );
}
