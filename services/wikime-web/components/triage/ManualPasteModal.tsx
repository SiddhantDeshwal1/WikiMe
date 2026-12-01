'use client';

import React, { useState } from 'react';
import { X, Sparkles, FileText, CheckCircle2, AlertCircle } from 'lucide-react';
import { toast } from 'sonner';
import { cn } from '@/lib/utils';
import type { DeadReportDTO } from '@/lib/dtos';

export interface ManualPasteModalProps {
  isOpen: boolean;
  item: DeadReportDTO | null;
  onClose: () => void;
  onSuccess: (itemId: string) => void;
}

/**
 * ManualPasteModal
 *
 * Specifications:
 * - Dialog for pasting raw article text or video transcript
 * - Multi-line textarea (min-height 200px, background #141414, border #292929)
 * - "Submit for AI Structuring" button
 * - On submit:
 *   - toast "Pasted content enqueued for AI Structuring (Flow A)"
 *   - removes item optimistically
 *   - closes dialog
 */
export function ManualPasteModal({
  isOpen,
  item,
  onClose,
  onSuccess,
}: ManualPasteModalProps) {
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

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 sm:p-6">
      {/* Backdrop */}
      <div
        className="fixed inset-0 bg-black/75 backdrop-blur-sm transition-opacity"
        onClick={onClose}
        aria-hidden="true"
      />

      {/* Dialog Body */}
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="manual-paste-title"
        className={cn(
          'relative z-50 w-full max-w-[680px] rounded-2xl bg-[#0F0F0F]',
          'border border-[#292929] shadow-2xl shadow-black p-6 text-[#EDEDED]',
          'animate-in fade-in zoom-in-95 duration-150'
        )}
      >
        {/* Header */}
        <div className="flex items-start justify-between pb-4 border-b border-[#222222]">
          <div className="space-y-1">
            <div className="flex items-center gap-2">
              <span className="p-1.5 rounded-lg bg-[#63A8F8]/10 text-[#63A8F8]">
                <FileText className="w-4 h-4" />
              </span>
              <h2 id="manual-paste-title" className="text-base font-semibold text-[#EDEDED]">
                Manual Scrape Recovery
              </h2>
            </div>
            <p className="text-xs text-[#999999]">
              Paste the article text or video transcript from your browser to bypass scraper blocks.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-lg text-[#777777] hover:text-[#EDEDED] hover:bg-[#1F1F1F] transition-colors"
            aria-label="Close dialog"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Target Source URL Info */}
        <div className="mt-4 p-3 rounded-lg bg-[#141414] border border-[#222222] text-xs">
          <div className="flex items-center justify-between text-[#888888] mb-1">
            <span className="font-mono text-[11px]">Failed Target Source</span>
            <span className="font-mono text-[11px] text-amber-400">{item.error_code}</span>
          </div>
          <p className="font-mono text-[12px] text-[#B4B4B4] truncate" title={item.source_url}>
            {item.source_url}
          </p>
        </div>

        {/* Paste Form */}
        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          <div>
            <label className="block text-xs font-medium text-[#AAAAAA] mb-1.5">
              Custom Title <span className="text-[#666666]">(optional)</span>
            </label>
            <input
              type="text"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="e.g. Distributed Consensus in Distributed RAG Architectures"
              className={cn(
                'w-full px-3.5 py-2 rounded-lg bg-[#141414] text-xs text-[#EDEDED]',
                'border border-[#292929] placeholder:text-[#555555]',
                'focus:outline-none focus:border-[#63A8F8]/60 focus:ring-1 focus:ring-[#63A8F8]/40 transition-colors'
              )}
            />
          </div>

          <div>
            <div className="flex items-center justify-between mb-1.5">
              <label className="block text-xs font-medium text-[#AAAAAA]">
                Raw Content / Transcript <span className="text-rose-400">*</span>
              </label>
              <span className="text-[11px] font-mono text-[#666666]">
                {wordCount} words • {charCount} chars
              </span>
            </div>
            <textarea
              required
              rows={8}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="Paste article body paragraphs, markdown, or YouTube auto-transcript here..."
              className={cn(
                'w-full min-h-[200px] p-3.5 rounded-lg text-xs leading-relaxed font-mono',
                'bg-[#141414] text-[#EDEDED] border border-[#292929]',
                'placeholder:text-[#555555] resize-y focus:outline-none',
                'focus:border-[#63A8F8]/60 focus:ring-1 focus:ring-[#63A8F8]/40 transition-colors'
              )}
            />
          </div>

          {/* Footer Actions */}
          <div className="pt-3 border-t border-[#222222] flex items-center justify-between">
            <div className="flex items-center gap-1.5 text-[11px] text-[#777777]">
              <Sparkles className="w-3.5 h-3.5 text-[#63A8F8]" />
              <span>Directs straight to AI Structuring (Flow A)</span>
            </div>

            <div className="flex items-center gap-2.5">
              <button
                type="button"
                onClick={onClose}
                className="px-3.5 py-1.5 rounded-lg text-xs font-medium text-[#A6A6A6] hover:text-[#EDEDED] hover:bg-[#1C1C1C] transition-colors"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={isSubmitting || !text.trim()}
                className={cn(
                  'flex items-center gap-2 px-4 py-1.5 rounded-lg text-xs font-medium',
                  'bg-[#63A8F8] text-black hover:bg-[#7db4f9] active:scale-95',
                  'transition-all duration-150 disabled:opacity-50 disabled:cursor-not-allowed shadow-md shadow-[#63A8F8]/20'
                )}
              >
                <CheckCircle2 className="w-3.5 h-3.5" />
                <span>Submit for AI Structuring</span>
              </button>
            </div>
          </div>
        </form>
      </div>
    </div>
  );
}
