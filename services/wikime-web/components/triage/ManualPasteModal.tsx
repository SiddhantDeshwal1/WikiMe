'use client';

import React, { useState } from 'react';
import { X, FileText, CheckCircle2 } from 'lucide-react';
import { toast } from 'sonner';
import { cn } from '@/lib/utils';
import type { DeadReportDTO } from '@/lib/dtos';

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

/**
 * ManualPasteModal
 *
 * Specifications:
 * - Dialog for pasting raw article text or video transcript
 * - Multi-line textarea (min-height 200px, background #141415)
 * - "Submit for AI Structuring" button
 * - On submit:
 *   - toast "Pasted content enqueued for AI Structuring (Flow A)"
 *   - removes item optimistically
 *   - closes dialog
 */
export function ManualPasteModal({ isOpen, item, onClose, onSuccess }: ManualPasteModalProps) {
  const [text, setText] = useState('');
  const [title, setTitle] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);

  if (!isOpen || !item) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmedText = text.trim();
    if (!trimmedText) {
      toast.error('Please paste transcript or article text before submitting.');
      return;
    }

    setIsSubmitting(true);

    try {
      // Synchronous optimistic feedback & remove item
      toast.success('Pasted content enqueued for AI Structuring (Flow A)', {
        description: `Bypassed scraper for ${new URL(item.source_url).hostname}. Directly routing to Vector Index.`,
      });

      const itemId = item.id;
      onSuccess(itemId);
      setText('');
      setTitle('');
      onClose();

      // Dispatch resolution to backend in background
      await fetch(`/api/v1/dead-reports/${itemId}/resolve`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          raw_text: trimmedText,
          title: title.trim() || undefined,
        }),
      }).catch((err) => {
        console.warn('Background resolve dead report call fallback:', err);
      });
    } catch (err) {
      console.error('Error submitting manual paste:', err);
    } finally {
      setIsSubmitting(false);
    }
  };

  const wordCount = text.trim() ? text.trim().split(/\s+/).length : 0;
  const charCount = text.length;
  const statusInfo = formatStatusLabel(item.error_code);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 sm:p-6">
      {/* Backdrop */}
      <div
        className="fixed inset-0 bg-[#0F0F10]/80 backdrop-blur-sm transition-[opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]"
        onClick={onClose}
        aria-hidden="true"
      />

      {/* Dialog Body */}
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="manual-paste-title"
        className={cn(
          'relative z-50 w-full max-w-[680px] rounded-2xl bg-[#19191B]',
          'border border-[#EDEDED]/[0.14] p-6 text-[#EDEDED]',
        )}
      >
        {/* Header */}
        <div className="flex items-start justify-between pb-4 border-b border-[#EDEDED]/[0.08]">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <FileText className="w-4 h-4 text-[#85858B]" strokeWidth={1.5} />
              <h2 id="manual-paste-title" className="text-base font-medium text-[#EDEDED]">
                Manual scrape recovery
              </h2>
            </div>
            <p className="text-xs text-[#A1A1A6]">
              Paste article text or video transcript from your browser to bypass scraper blocks
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className={cn(
              'p-1.5 rounded-lg text-[#85858B] hover:text-[#EDEDED] hover:bg-[#232325] cursor-pointer',
              'transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70',
            )}
            aria-label="Close dialog"
          >
            <X className="w-4 h-4" strokeWidth={1.5} />
          </button>
        </div>

        {/* Target Source URL Info */}
        <div className="mt-4 p-3 rounded-lg bg-[#141415] border border-[#EDEDED]/[0.08] text-xs">
          <div className="flex items-center justify-between mb-1">
            <span className="text-xs text-[#85858B]">Failed source</span>
            <span
              className={cn(
                'font-mono text-xs tabular-nums',
                statusInfo.isNegative ? 'text-[#E5484D]' : 'text-[#E09F3E]',
              )}
            >
              {statusInfo.label}
            </span>
          </div>
          <p className="font-mono text-xs text-[#A1A1A6] truncate" title={item.source_url}>
            {item.source_url}
          </p>
        </div>

        {/* Paste Form */}
        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          <div>
            <label
              htmlFor="manual-paste-custom-title"
              className="block text-xs font-medium text-[#A1A1A6] mb-1.5"
            >
              Custom title <span className="text-[#85858B] font-normal">(optional)</span>
            </label>
            <input
              id="manual-paste-custom-title"
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. Distributed Consensus in Distributed RAG Architectures"
              className={cn(
                'w-full h-9 px-3 rounded-lg bg-[#141415] text-sm text-[#EDEDED]',
                'border border-[#EDEDED]/[0.08] placeholder:text-[#85858B]',
                'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70',
              )}
            />
          </div>

          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label
                htmlFor="manual-paste-raw-text"
                className="block text-xs font-medium text-[#A1A1A6]"
              >
                Raw content or transcript <span className="text-[#E5484D]">*</span>
              </label>
              <span className="text-xs font-mono text-[#85858B] tabular-nums">
                {wordCount} words · {charCount} chars
              </span>
            </div>
            <textarea
              id="manual-paste-raw-text"
              required
              rows={8}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="Paste article body paragraphs, markdown, or YouTube auto-transcript here"
              className={cn(
                'w-full min-h-[200px] p-3 rounded-lg text-xs leading-relaxed font-mono',
                'bg-[#141415] text-[#EDEDED] border border-[#EDEDED]/[0.08]',
                'placeholder:text-[#85858B] resize-y',
                'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70',
              )}
            />
          </div>

          {/* Footer Actions */}
          <div className="pt-4 border-t border-[#EDEDED]/[0.08] flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <span className="text-xs text-[#85858B]">
              Enqueues directly for content structuring
            </span>

            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                onClick={onClose}
                className={cn(
                  'h-9 px-3 rounded-lg text-xs font-medium text-[#A1A1A6] hover:text-[#EDEDED] hover:bg-[#232325] cursor-pointer',
                  'transition-[color,background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70',
                )}
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={isSubmitting || !text.trim()}
                className={cn(
                  'inline-flex items-center gap-2 h-9 px-4 rounded-lg text-xs font-medium cursor-pointer',
                  'bg-[#EDEDED] text-[#141415] hover:bg-[#D6D6D8]',
                  'transition-[color,background-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E09F3E]/70',
                  'disabled:opacity-40 disabled:cursor-not-allowed',
                )}
              >
                <CheckCircle2 className="w-4 h-4" strokeWidth={1.5} />
                <span>Submit for AI Structuring</span>
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
