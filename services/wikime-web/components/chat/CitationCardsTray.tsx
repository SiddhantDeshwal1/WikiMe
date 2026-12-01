'use client';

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
    <div className={`mt-4 pt-3 border-t border-[#1F1F1F] space-y-2 select-none ${className}`}>
      {/* Sources tray header */}
      <div className="flex items-center gap-1.5 text-xs text-[#A6A6A6] font-mono mb-2">
        <BookOpen className="w-3.5 h-3.5 text-[#A6A6A6]" />
        <span>Sources & Provenance ({citations.length})</span>
      </div>

      {/* Citation cards */}
      <div className="flex flex-col gap-2">
        {citations.map((citation) => {
          const isExpanded = !!expandedIds[citation.item_id];
          const rawScore = citation.similarity;
          const percentage = Math.round(rawScore > 1 ? rawScore : rawScore * 100);
          const isHighMatch = percentage >= 90;

          return (
            <div
              key={citation.item_id}
              className="rounded-lg border border-[#242424] bg-[#141414] transition-all duration-150 overflow-hidden"
            >
              {/* Card Header Pill (Clickable) */}
              <button
                type="button"
                onClick={() => toggleExpand(citation.item_id)}
                aria-expanded={isExpanded}
                className="w-full flex items-center justify-between gap-3 px-3 py-2 text-left hover:bg-[#1B1B1B] transition-colors focus:outline-none"
              >
                <div className="flex items-center gap-2 min-w-0 flex-1">
                  <span className="text-xs font-medium text-[#EDEDED] truncate">
                    {citation.title}
                  </span>
                </div>

                <div className="flex items-center gap-2 shrink-0">
                  {/* Similarity Badge */}
                  <span
                    className={`px-2 py-0.5 text-[11px] font-mono font-medium rounded-full border ${
                      isHighMatch
                        ? 'bg-[#48A04C]/15 text-[#48A04C] border-[#48A04C]/30'
                        : 'bg-[#63A8F8]/15 text-[#63A8F8] border-[#63A8F8]/30'
                    }`}
                  >
                    {percentage}% match
                  </span>

                  {isExpanded ? (
                    <ChevronUp className="w-3.5 h-3.5 text-[#A6A6A6]" />
                  ) : (
                    <ChevronDown className="w-3.5 h-3.5 text-[#A6A6A6]" />
                  )}
                </div>
              </button>

              {/* Collapsible details */}
              {isExpanded && (
                <div className="px-3 pb-3 pt-1 border-t border-[#1F1F1F] bg-[#0E0E0E] text-left">
                  {citation.snippet && (
                    <div className="p-2.5 rounded-md bg-[#080808] border border-[#1F1F1F] text-xs text-[#B4B4B4] leading-relaxed font-mono">
                      &ldquo;{citation.snippet}&rdquo;
                    </div>
                  )}

                  {citation.url ? (
                    <div className="mt-2.5 flex items-center justify-between">
                      <a
                        href={citation.url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1.5 text-xs text-[#63A8F8] hover:underline focus:outline-none"
                      >
                        <span className="truncate max-w-[280px] sm:max-w-[400px]">
                          {citation.url}
                        </span>
                        <ExternalLink className="w-3 h-3 shrink-0" />
                      </a>

                      <span className="text-[10px] text-[#7F8C8D] font-mono">
                        ID: {citation.item_id}
                      </span>
                    </div>
                  ) : (
                    <div className="mt-2 text-[10px] text-[#7F8C8D] font-mono">
                      ID: {citation.item_id} (Internal Note)
                    </div>
                  )}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export default CitationCardsTray;
