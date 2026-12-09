'use client';

import { Collapse } from '@/components/motion/Collapse';

import React, { useState } from 'react';
import { ExternalLink, ChevronDown, ChevronUp, BookOpen } from 'lucide-react';
import { CitationItemDTO } from '@/lib/dtos';

export interface CitationCardsTrayProps {
  citations: CitationItemDTO[];
  className?: string;
}

export function CitationCardsTray({ citations, className = '' }: CitationCardsTrayProps) {
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});

  if (!citations || citations.length === 0) {
    return null;
  }

  const toggleExpand = (itemId: string) => {
    setExpandedIds((prev) => ({
      ...prev,
      [itemId]: !prev[itemId],
    }));
  };

  return (
    <div
      className={`mt-4 pt-3 border-t border-[var(--border-hairline)] space-y-2 select-none ${className}`}
    >
      {/* Sources tray header */}
      <div className="flex items-center gap-2">
        <BookOpen
          className="w-4 h-4 text-[var(--text-muted)] shrink-0"
          strokeWidth={1.5}
          aria-hidden="true"
        />
        <span className="text-xs font-medium text-[var(--text-secondary)]">Sources</span>
        <span className="text-xs font-mono text-[var(--text-muted)] tabular-nums">
          {citations.length}
        </span>
      </div>

      {/* Citation cards */}
      <div className="flex flex-col gap-2">
        {citations.map((citation) => {
          const isExpanded = !!expandedIds[citation.item_id];
          const rawScore = citation.similarity;
          const percentage = Math.round(rawScore > 1 ? rawScore : rawScore * 100);
          const isHighMatch = percentage >= 90;
          const hasAccentRule = isHighMatch || isExpanded;

          return (
            <div
              key={citation.item_id}
              className={`rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] overflow-hidden transition-[border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none ${
                hasAccentRule ? 'border-l-2 border-l-[var(--accent)]' : ''
              }`}
            >
              {/* Card Header Row (Clickable) */}
              <button
                type="button"
                onClick={() => toggleExpand(citation.item_id)}
                aria-expanded={isExpanded}
                className="w-full px-4 py-3 flex items-center justify-between gap-3 text-left cursor-pointer hover:bg-[var(--bg-raised)] transition-[background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent-ring)]"
              >
                <div className="flex items-center gap-2 min-w-0 flex-1">
                  <span className="text-[13px] font-medium text-[var(--text-primary)] truncate">
                    {citation.title}
                  </span>
                </div>

                <div className="flex items-center gap-3 shrink-0">
                  {/* Similarity rank */}
                  <span
                    className={`text-xs font-mono tabular-nums ${
                      isHighMatch ? 'text-[var(--semantic-positive)]' : 'text-[var(--accent-ring)]'
                    }`}
                  >
                    {percentage}% match
                  </span>

                  {isExpanded ? (
                    <ChevronUp
                      className="w-4 h-4 text-[var(--text-muted)] shrink-0"
                      strokeWidth={1.5}
                      aria-hidden="true"
                    />
                  ) : (
                    <ChevronDown
                      className="w-4 h-4 text-[var(--text-muted)] shrink-0"
                      strokeWidth={1.5}
                      aria-hidden="true"
                    />
                  )}
                </div>
              </button>

              {/* Expanded excerpt drawer */}
              <Collapse open={isExpanded}>
                <div className="px-4 py-3 border-t border-[var(--border-hairline)] bg-[var(--bg-page)] text-left">
                  {citation.snippet && (
                    <p className="text-[13px] leading-5 text-[var(--text-secondary)] select-text">
                      {citation.snippet}
                    </p>
                  )}

                  {citation.url ? (
                    <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                      <a
                        href={citation.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-2 min-w-0 text-xs text-[var(--accent-ring)] hover:underline underline-offset-4 rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
                      >
                        <span className="truncate max-w-[260px] sm:max-w-[400px]">
                          {citation.url}
                        </span>
                        <ExternalLink
                          className="w-4 h-4 shrink-0"
                          strokeWidth={1.5}
                          aria-hidden="true"
                        />
                      </a>

                      <span className="tabular-nums font-mono text-xs text-[var(--text-muted)] shrink-0">
                        ID: {citation.item_id}
                      </span>
                    </div>
                  ) : (
                    <div className="mt-2 tabular-nums font-mono text-xs text-[var(--text-muted)]">
                      ID: {citation.item_id} · Internal note
                    </div>
                  )}
                </div>
              </Collapse>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default CitationCardsTray;
