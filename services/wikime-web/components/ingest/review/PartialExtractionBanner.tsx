'use client';

import React from 'react';
import { AlertTriangle } from 'lucide-react';
import type { IngestSourceDTO } from '@/lib/dtos';
import { extractUnreadablePages } from '@/lib/ingestDisplay';

export interface PartialExtractionBannerProps {
  partialSources: IngestSourceDTO[];
}

/**
 * Persistent, non-collapsible warning banner rendered outside ThoughtChain
 * whenever one or more uploaded sources were only partially extracted.
 */
export function PartialExtractionBanner({ partialSources }: PartialExtractionBannerProps) {
  if (partialSources.length === 0) {
    return null;
  }

  return (
    <div
      role="alert"
      aria-label="Partial extraction warning"
      data-testid="partial-extraction-banner"
      className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-3 space-y-2 text-xs"
    >
      <div className="flex flex-wrap items-center gap-2">
        <AlertTriangle
          className="w-4 h-4 shrink-0 text-amber-400"
          strokeWidth={2}
          aria-hidden="true"
        />
        <span className="inline-flex items-center rounded-full border border-amber-500/35 bg-amber-500/15 px-2 py-0.5 text-[11px] font-medium text-amber-200">
          Partially extracted
        </span>
        <span className="text-amber-100">
          Some pages could not be read. Review affected pages below.
        </span>
      </div>
      <ul className="space-y-1.5 pl-6">
        {partialSources.map((src) => {
          const unreadablePages = extractUnreadablePages(src);
          return (
            <li
              key={src.source_id || src.id || src.original_filename || 'partial-source'}
              className="space-y-0.5 text-[var(--text-primary,#EDEDED)]"
            >
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{src.original_filename || 'Uploaded file'}</span>
                {unreadablePages.length > 0 && (
                  <span className="font-sans tabular-nums text-amber-200">
                    Unreadable pages: {unreadablePages.join(', ')}
                  </span>
                )}
              </div>
              {src.extraction_error_message && (
                <p className="text-[var(--text-secondary,#A1A1A6)] break-words">
                  {src.extraction_error_message}
                </p>
              )}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
