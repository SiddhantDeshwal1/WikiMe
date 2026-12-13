'use client';

import React, { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { AlertCircle, FileText, X } from 'lucide-react';
import { toast } from 'sonner';
import { MotionDialog } from '@/components/motion/MotionDialog';
import { resolveDeadReport } from '@/lib/apiClient';
import type { DeadReportDTO } from '@/lib/dtos';
import { cn } from '@/lib/utils';

export interface ManualPasteModalProps {
  isOpen: boolean;
  item: DeadReportDTO | null;
  onClose: () => void;
  onSuccess: (itemId: string) => void;
}

function formatStatusLabel(errorCode: string): { label: string; isNegative: boolean } {
  const code = errorCode.toUpperCase();
  if (code.includes('403') || code.includes('BOT_BLOCK')) {
    return { label: '403 Bot block', isNegative: false };
  }
  if (code.includes('429')) {
    return { label: '429 Rate limit', isNegative: false };
  }
  if (code.includes('404')) {
    return { label: '404 Not found', isNegative: true };
  }
  return { label: errorCode, isNegative: true };
}

export function ManualPasteModal({ isOpen, item, onClose, onSuccess }: ManualPasteModalProps) {
  const queryClient = useQueryClient();
  const [text, setText] = useState('');
  const [title, setTitle] = useState('');
  const [submitError, setSubmitError] = useState<string | null>(null);

  const resolveMutation = useMutation({
    mutationFn: ({
      reportId,
      rawText,
      customTitle,
    }: {
      reportId: string;
      rawText: string;
      customTitle?: string;
    }) =>
      resolveDeadReport(reportId, {
        raw_text: rawText,
        title: customTitle,
      }),
    onSuccess: (_res, { reportId }) => {
      let hostname = 'source';
      if (item?.source_url) {
        try {
          hostname = new URL(item.source_url).hostname;
        } catch {
          hostname = item.source_url;
        }
      }
      toast.success('Pasted content submitted for indexing', {
        description: `Recovered ${hostname} via manual text submission.`,
      });
      setSubmitError(null);
      setText('');
      setTitle('');
      void queryClient.invalidateQueries({ queryKey: ['dead-reports'] });
      void queryClient.invalidateQueries({ queryKey: ['memories'] });
      void queryClient.invalidateQueries({ queryKey: ['search'] });
      onSuccess(reportId);
      onClose();
    },
    onError: (err) => {
      const msg = err instanceof Error ? err.message : 'Unable to resolve failed ingestion.';
      setSubmitError(msg);
      toast.error(msg);
    },
  });

  if (!item) return null;

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedText = text.trim();
    if (!trimmedText) {
      setSubmitError('Please paste transcript or article text before submitting.');
      return;
    }
    setSubmitError(null);
    resolveMutation.mutate({
      reportId: item.id,
      rawText: trimmedText,
      customTitle: title.trim() || undefined,
    });
  };

  const wordCount = text.trim() ? text.trim().split(/\s+/).length : 0;
  const charCount = text.length;
  const statusInfo = formatStatusLabel(item.error_code);

  return (
    <MotionDialog
      open={isOpen}
      onOpenChange={(next) => {
        if (!next) onClose();
      }}
      title="Manual paste"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="manual-paste-title"
        className={cn(
          'fixed left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2 z-50 w-[calc(100%-2rem)] max-h-[90dvh] overflow-y-auto max-w-[680px] rounded-2xl bg-[var(--bg-card)]',
          'border border-[var(--border-strong)] p-6 text-[var(--text-primary)]',
        )}
      >
        {/* Header */}
        <div className="flex items-start justify-between pb-4 border-b border-[var(--border-hairline)]">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <FileText className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={2} />
              <h2
                id="manual-paste-title"
                className="text-base font-medium text-[var(--text-primary)]"
              >
                Manual scrape recovery
              </h2>
            </div>
            <p className="text-xs text-[var(--text-secondary)]">
              Paste article text or video transcript from your browser to recover this failed source
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className={cn(
              'p-2 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] cursor-pointer',
              'transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
            )}
            aria-label="Close dialog"
          >
            <X className="w-4 h-4" strokeWidth={2} />
          </button>
        </div>

        {/* Target Source URL Info */}
        <div className="mt-4 px-4 py-3 rounded-lg bg-[var(--bg-page)] border border-[var(--border-hairline)] text-xs">
          <div className="flex items-center justify-between gap-2 mb-1">
            <span className="text-xs text-[var(--text-muted)]">Failed source</span>
            <span
              className={cn(
                'inline-flex items-center gap-2 font-sans text-xs tabular-nums',
                statusInfo.isNegative
                  ? 'text-[var(--semantic-negative)]'
                  : 'text-[var(--text-secondary)]',
              )}
            >
              <span
                className={cn(
                  'w-1.5 h-1.5 rounded-full shrink-0',
                  statusInfo.isNegative
                    ? 'bg-[var(--semantic-negative)]'
                    : 'bg-[var(--text-muted)]',
                )}
                aria-hidden="true"
              />
              <span>{statusInfo.label}</span>
            </span>
          </div>
          <p
            className="font-sans tabular-nums text-xs text-[var(--text-secondary)] truncate"
            title={item.source_url}
          >
            {item.source_url}
          </p>
        </div>

        {submitError && (
          <div
            role="alert"
            className="mt-4 flex items-start gap-2 rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] px-3 py-2 text-xs text-[var(--semantic-negative-text,#ff8a8d)]"
          >
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" strokeWidth={2} aria-hidden="true" />
            <span>{submitError}</span>
          </div>
        )}

        {/* Paste Form */}
        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          <div>
            <label
              htmlFor="manual-paste-custom-title"
              className="block text-xs font-medium text-[var(--text-secondary)] mb-2"
            >
              Custom title <span className="text-[var(--text-muted)] font-normal">(optional)</span>
            </label>
            <input
              id="manual-paste-custom-title"
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. Distributed Consensus in Distributed RAG Architectures"
              className={cn(
                'w-full h-9 px-3 rounded-lg bg-[var(--bg-raised)] text-sm text-[var(--text-primary)]',
                'border border-[var(--border-hairline)] placeholder:text-[var(--text-muted)]',
                'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
              )}
            />
          </div>

          <div>
            <div className="flex items-center justify-between gap-2 mb-2">
              <label
                htmlFor="manual-paste-raw-text"
                className="block text-xs font-medium text-[var(--text-secondary)]"
              >
                Raw content or transcript <span className="text-[var(--semantic-negative)]">*</span>
              </label>
              <span className="text-xs font-sans text-[var(--text-muted)] tabular-nums">
                {wordCount} words · {charCount} chars
              </span>
            </div>
            <textarea
              id="manual-paste-raw-text"
              required
              rows={8}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="Paste article body paragraphs, markdown, or transcript here"
              className={cn(
                'w-full min-h-[200px] px-4 py-3 rounded-lg text-xs leading-5 font-mono',
                'bg-[var(--bg-raised)] text-[var(--text-primary)] border border-[var(--border-hairline)]',
                'placeholder:text-[var(--text-muted)] resize-y',
                'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
              )}
            />
          </div>

          {/* Footer Actions */}
          <div className="pt-4 border-t border-[var(--border-hairline)] flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <span className="text-xs text-[var(--text-muted)]">
              Submits pasted text for structuring and indexing
            </span>

            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={onClose}
                className={cn(
                  'h-9 px-3 rounded-lg text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] cursor-pointer',
                  'transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
                )}
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={resolveMutation.isPending || !text.trim()}
                className={cn(
                  'inline-flex items-center justify-center h-9 px-4 rounded-lg text-xs font-medium cursor-pointer',
                  'bg-[var(--btn-primary-bg)] hover:bg-[var(--btn-primary-hover)] text-[var(--btn-primary-ink)]',
                  'shadow-[inset_0_1px_0_rgba(255,255,255,0.22)]',
                  'transition-[color,background-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
                  'disabled:opacity-40 disabled:cursor-not-allowed',
                )}
              >
                {resolveMutation.isPending ? 'Submitting...' : 'Submit for AI Structuring'}
              </button>
            </div>
          </div>
        </form>
      </div>
    </MotionDialog>
  );
}
