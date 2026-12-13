'use client';

import React, { useState } from 'react';
import {
  BookOpen,
  ChevronDown,
  ChevronUp,
  Download,
  ExternalLink,
  FileText,
  Loader2,
} from 'lucide-react';
import { toast } from 'sonner';
import { Collapse } from '@/components/motion/Collapse';
import { apiFetch } from '@/lib/apiClient';
import type { CitationItemDTO } from '@/lib/dtos';

export interface CitationCardsTrayProps {
  citations: CitationItemDTO[];
  className?: string;
}

function formatNumericScore(citation: CitationItemDTO): string {
  const raw =
    typeof citation.rerank_score === 'number' && Number.isFinite(citation.rerank_score)
      ? citation.rerank_score
      : citation.similarity;
  if (!Number.isFinite(raw)) return '0.00';
  const normalized = raw > 1 && raw <= 100 ? raw / 100 : raw;
  return normalized.toFixed(2);
}

function getCitationKey(citation: CitationItemDTO, index: number): string {
  return citation.chunk_id || `${citation.item_id}-${index}`;
}

function parseDownloadFilename(contentDisposition: string | null, fallback: string): string {
  if (!contentDisposition) return fallback;
  const utf8Match = contentDisposition.match(/filename\*\s*=\s*UTF-8''([^;\n]+)/i);
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1].trim());
    } catch {
      return utf8Match[1].trim();
    }
  }
  const asciiMatch = contentDisposition.match(/filename\s*=\s*"?([^";\n]+)"?/i);
  if (asciiMatch?.[1]) {
    return asciiMatch[1].trim();
  }
  return fallback;
}

export async function downloadAuthenticatedSource(
  downloadUrl: string,
  fallbackFilename?: string | null,
): Promise<void> {
  const response = await apiFetch(downloadUrl, { method: 'GET' });
  if (!response.ok) {
    throw new Error(`Unable to download source (status ${response.status}).`);
  }

  const blob = await response.blob();
  const filename = parseDownloadFilename(
    typeof response.headers?.get === 'function'
      ? response.headers.get('Content-Disposition')
      : null,
    fallbackFilename?.trim() || 'source',
  );

  const objectUrl = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = filename;
    anchor.rel = 'noopener';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    setTimeout(() => {
      if (typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(objectUrl);
      }
    }, 1000);
  }
}

export function CitationCardsTray({ citations, className = '' }: CitationCardsTrayProps) {
  const [expandedIds, setExpandedIds] = useState<Record<string, boolean>>({});
  const [downloadingKey, setDownloadingKey] = useState<string | null>(null);

  if (!citations || citations.length === 0) {
    return null;
  }

  const toggleExpand = (key: string) => {
    setExpandedIds((prev) => ({
      ...prev,
      [key]: !prev[key],
    }));
  };

  const handleDownload = async (key: string, citation: CitationItemDTO) => {
    if (!citation.source_download_url || downloadingKey === key) return;
    setDownloadingKey(key);
    try {
      await downloadAuthenticatedSource(citation.source_download_url, citation.filename);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to download source file.';
      toast.error(msg);
    } finally {
      setDownloadingKey((prev) => (prev === key ? null : prev));
    }
  };

  return (
    <div
      className={`mt-4 pt-3 border-t border-[var(--border-hairline)] space-y-2 select-none ${className}`}
    >
      {/* Sources tray header */}
      <div className="flex items-center gap-2">
        <BookOpen
          className="w-4 h-4 text-[var(--text-muted)] shrink-0"
          strokeWidth={2}
          aria-hidden="true"
        />
        <span className="text-xs font-medium text-[var(--text-secondary)]">Sources</span>
        <span className="text-xs font-sans text-[var(--text-muted)] tabular-nums">
          {citations.length}
        </span>
      </div>

      {/* Citation cards */}
      <div className="flex flex-col gap-2">
        {citations.map((citation, idx) => {
          const cardKey = getCitationKey(citation, idx);
          const isExpanded = !!expandedIds[cardKey];
          const scoreLabel = formatNumericScore(citation);
          const numericScore = Number(scoreLabel);
          const isHighMatch = numericScore >= 0.85;
          const hasAccentRule = isHighMatch || isExpanded;
          const externalUrl = citation.source_url || citation.url || null;
          const hasPageNumber = citation.page_number !== null && citation.page_number !== undefined;

          return (
            <div
              key={cardKey}
              className={`rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] overflow-hidden transition-[border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none ${
                hasAccentRule ? 'border-l-2 border-l-[var(--accent)]' : ''
              }`}
            >
              {/* Card Header Row */}
              <button
                type="button"
                onClick={() => toggleExpand(cardKey)}
                aria-expanded={isExpanded}
                className="w-full px-4 py-3 flex items-center justify-between gap-3 text-left cursor-pointer hover:bg-[var(--bg-raised)] transition-[background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent-ring)]"
              >
                <div className="flex items-center gap-2 min-w-0 flex-1">
                  <span className="text-[13px] font-medium text-[var(--text-primary)] truncate">
                    {citation.title || citation.filename || 'Saved memory'}
                  </span>
                  {citation.filename && citation.filename !== citation.title && (
                    <span className="hidden sm:inline-flex items-center gap-1 rounded-md bg-[var(--bg-raised)] border border-[var(--border-hairline)] px-1.5 py-0.5 text-[11px] font-sans tabular-nums text-[var(--text-secondary)] truncate max-w-[160px]">
                      <FileText className="w-3 h-3 shrink-0" strokeWidth={2} aria-hidden="true" />
                      <span className="truncate">{citation.filename}</span>
                    </span>
                  )}
                  {hasPageNumber && (
                    <span className="inline-flex items-center rounded-md bg-[var(--bg-raised)] border border-[var(--border-hairline)] px-1.5 py-0.5 text-[11px] font-sans text-[var(--text-secondary)] shrink-0 tabular-nums">
                      p. {citation.page_number}
                    </span>
                  )}
                </div>

                <div className="flex items-center gap-3 shrink-0">
                  <span
                    className={`text-xs font-sans tabular-nums ${
                      isHighMatch ? 'text-[var(--semantic-positive)]' : 'text-[var(--accent-ring)]'
                    }`}
                  >
                    {scoreLabel}
                  </span>

                  {isExpanded ? (
                    <ChevronUp
                      className="w-4 h-4 text-[var(--text-muted)] shrink-0"
                      strokeWidth={2}
                      aria-hidden="true"
                    />
                  ) : (
                    <ChevronDown
                      className="w-4 h-4 text-[var(--text-muted)] shrink-0"
                      strokeWidth={2}
                      aria-hidden="true"
                    />
                  )}
                </div>
              </button>

              {/* Expanded excerpt drawer */}
              <Collapse open={isExpanded}>
                <div className="px-4 py-3 border-t border-[var(--border-hairline)] bg-[var(--bg-page)] text-left space-y-3">
                  {citation.snippet && (
                    <p className="text-[13px] leading-5 text-[var(--text-secondary)] select-text">
                      {citation.snippet}
                    </p>
                  )}

                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="flex flex-wrap items-center gap-3 min-w-0">
                      {citation.source_download_url && (
                        <button
                          type="button"
                          onClick={() => void handleDownload(cardKey, citation)}
                          disabled={downloadingKey === cardKey}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] cursor-pointer disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
                        >
                          {downloadingKey === cardKey ? (
                            <Loader2
                              className="w-3.5 h-3.5 animate-spin"
                              strokeWidth={2}
                              aria-hidden="true"
                            />
                          ) : (
                            <Download className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                          )}
                          <span>Download {citation.filename || 'source'}</span>
                        </button>
                      )}

                      {externalUrl && (
                        <a
                          href={externalUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1.5 min-w-0 text-xs text-[var(--accent-ring)] hover:underline underline-offset-4 rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
                        >
                          <span className="truncate max-w-[260px] sm:max-w-[380px]">
                            {externalUrl}
                          </span>
                          <ExternalLink
                            className="w-3.5 h-3.5 shrink-0"
                            strokeWidth={2}
                            aria-hidden="true"
                          />
                        </a>
                      )}
                    </div>

                    <span className="tabular-nums font-sans text-[var(--text-muted)] shrink-0">
                      {citation.filename ? `${citation.filename} · ` : ''}
                      {hasPageNumber ? `p. ${citation.page_number} · ` : ''}
                      {citation.item_id}
                    </span>
                  </div>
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
