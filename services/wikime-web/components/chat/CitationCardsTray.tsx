'use client';

import React, { useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  ChevronDown,
  ChevronUp,
  Download,
  ExternalLink,
  FileSearch,
  FileText,
  Loader2,
} from 'lucide-react';
import { toast } from 'sonner';
import { Collapse } from '@/components/motion/Collapse';
import { ApiError, apiFetch, getMemoryEvidence } from '@/lib/apiClient';
import type { CitationItemDTO, EvidenceInspectionDTO } from '@/lib/dtos';

export interface CitationCardsTrayProps {
  citations: CitationItemDTO[];
  className?: string;
}

function formatNumericScore(citation: CitationItemDTO): string | null {
  const raw =
    typeof citation.rerank_score === 'number' && Number.isFinite(citation.rerank_score)
      ? citation.rerank_score
      : typeof citation.similarity === 'number' && Number.isFinite(citation.similarity)
        ? citation.similarity
        : null;
  if (raw === null) return null;
  const normalized = raw > 1 && raw <= 100 ? raw / 100 : raw;
  return normalized.toFixed(2);
}

function formatSourceDate(rawDate: string | null | undefined): string | null {
  if (!rawDate || !rawDate.trim()) return null;
  const parsed = Date.parse(rawDate);
  if (Number.isNaN(parsed)) return rawDate.trim();
  return new Date(parsed).toISOString().slice(0, 10);
}

function getCitationKey(citation: CitationItemDTO, index: number): string {
  return citation.evidence_id || citation.chunk_id || `${citation.item_id}-${index}`;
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
  const [loadingEvidenceKey, setLoadingEvidenceKey] = useState<string | null>(null);
  const [evidenceByKey, setEvidenceByKey] = useState<Record<string, EvidenceInspectionDTO>>({});
  const [evidenceErrorByKey, setEvidenceErrorByKey] = useState<
    Record<string, { message: string; unavailable: boolean }>
  >({});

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

  const handleInspectEvidence = async (
    key: string,
    citation: CitationItemDTO,
    evidenceId: string,
  ) => {
    if (!citation.item_id || loadingEvidenceKey === key || evidenceByKey[key]) {
      return;
    }
    setLoadingEvidenceKey(key);
    setEvidenceErrorByKey((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });

    try {
      const versionId = citation.version_id ?? citation.item_version_id ?? null;
      const result = await getMemoryEvidence(citation.item_id, evidenceId, {
        versionId,
        sourceRevisionId: citation.source_revision_id,
      });

      if (result.available === false) {
        setEvidenceErrorByKey((prev) => ({
          ...prev,
          [key]: {
            message: result.reason?.trim() || 'Source evidence is unavailable or deleted.',
            unavailable: true,
          },
        }));
      } else {
        setEvidenceByKey((prev) => ({
          ...prev,
          [key]: result,
        }));
      }
    } catch (err) {
      const isUnavailable =
        err instanceof ApiError && (err.status === 404 || err.code === 'EVIDENCE_UNAVAILABLE');
      const msg = isUnavailable
        ? 'Source evidence is unavailable or deleted.'
        : err instanceof Error && err.message
          ? err.message
          : 'Unable to load source evidence.';
      setEvidenceErrorByKey((prev) => ({
        ...prev,
        [key]: {
          message: msg,
          unavailable: isUnavailable,
        },
      }));
    } finally {
      setLoadingEvidenceKey((prev) => (prev === key ? null : prev));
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
          const isUnavailable =
            Boolean(citation.source_unavailable) || citation.available === false;
          const scoreLabel = isUnavailable ? null : formatNumericScore(citation);
          const numericScore = scoreLabel !== null ? Number(scoreLabel) : 0;
          const isHighMatch = scoreLabel !== null && numericScore >= 0.85;
          const hasAccentRule = !isUnavailable && (isHighMatch || isExpanded);
          const externalUrl = isUnavailable ? null : citation.source_url || citation.url || null;
          const hasPageNumber =
            !isUnavailable && citation.page_number !== null && citation.page_number !== undefined;
          const resolvedEvidenceId = citation.evidence_id || citation.chunk_id || null;
          const inspectedEvidence = evidenceByKey[cardKey];
          const evidenceError = evidenceErrorByKey[cardKey];
          const isInspecting = loadingEvidenceKey === cardKey;
          const displayExcerpt =
            inspectedEvidence?.excerpt?.trim() || (!isUnavailable ? citation.snippet : '');
          const resolvedSourceRevisionId =
            inspectedEvidence?.source_revision_id || citation.source_revision_id || null;
          const formattedDate = formatSourceDate(inspectedEvidence?.source_created_at);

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
                  {citation.label && (
                    <span className="inline-flex items-center rounded-md bg-[var(--bg-raised)] border border-[var(--border-hairline)] px-1.5 py-0.5 text-[11px] font-mono text-[var(--text-secondary)] shrink-0">
                      {citation.label}
                    </span>
                  )}

                  {isUnavailable ? (
                    <span className="inline-flex items-center gap-1.5 text-[13px] font-medium text-[var(--text-muted)] truncate">
                      <AlertTriangle
                        className="w-3.5 h-3.5 text-[#f5a623] shrink-0"
                        strokeWidth={2}
                        aria-hidden="true"
                      />
                      <span className="truncate">Source removed or inaccessible</span>
                    </span>
                  ) : (
                    <>
                      <span className="text-[13px] font-medium text-[var(--text-primary)] truncate">
                        {citation.title || citation.filename || 'Saved memory'}
                      </span>
                      {citation.filename && citation.filename !== citation.title && (
                        <span className="hidden sm:inline-flex items-center gap-1 rounded-md bg-[var(--bg-raised)] border border-[var(--border-hairline)] px-1.5 py-0.5 text-[11px] font-sans tabular-nums text-[var(--text-secondary)] truncate max-w-[160px]">
                          <FileText
                            className="w-3 h-3 shrink-0"
                            strokeWidth={2}
                            aria-hidden="true"
                          />
                          <span className="truncate">{citation.filename}</span>
                        </span>
                      )}
                      {hasPageNumber && (
                        <span className="inline-flex items-center rounded-md bg-[var(--bg-raised)] border border-[var(--border-hairline)] px-1.5 py-0.5 text-[11px] font-sans text-[var(--text-secondary)] shrink-0 tabular-nums">
                          p. {citation.page_number}
                        </span>
                      )}
                    </>
                  )}
                </div>

                <div className="flex items-center gap-3 shrink-0">
                  {scoreLabel !== null && (
                    <span
                      title="Match score"
                      aria-label={`Match score ${scoreLabel}`}
                      className={`text-xs font-sans tabular-nums ${
                        isHighMatch
                          ? 'text-[var(--semantic-positive)]'
                          : 'text-[var(--accent-ring)]'
                      }`}
                    >
                      {scoreLabel}
                    </span>
                  )}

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
                  {isUnavailable ? (
                    <div
                      data-testid="citation-unavailable-state"
                      className="rounded-lg border border-[rgba(245,166,35,0.3)] bg-[rgba(245,166,35,0.08)] px-3 py-2 text-xs text-[var(--text-secondary)] space-y-1"
                    >
                      <p className="font-medium text-[var(--text-primary)]">
                        Source removed or inaccessible
                      </p>
                      <p>
                        {citation.reason?.trim() ||
                          'This source was deleted or is no longer accessible in this workspace.'}
                      </p>
                    </div>
                  ) : (
                    <>
                      {inspectedEvidence?.section_heading_path &&
                        inspectedEvidence.section_heading_path.length > 0 && (
                          <div className="text-[11px] font-medium text-[var(--text-muted)] select-text">
                            {inspectedEvidence.section_heading_path.join(' › ')}
                          </div>
                        )}

                      {inspectedEvidence?.contextual_prefix && (
                        <p className="text-xs italic text-[var(--text-muted)] select-text">
                          {inspectedEvidence.contextual_prefix}
                        </p>
                      )}

                      {displayExcerpt && (
                        <p className="text-[13px] leading-5 text-[var(--text-secondary)] select-text">
                          {displayExcerpt}
                        </p>
                      )}

                      {evidenceError && (
                        <div
                          role="status"
                          className="rounded-lg border border-[rgba(229,72,77,0.35)] bg-[rgba(229,72,77,0.08)] px-3 py-2 text-xs text-[var(--semantic-negative-text,#ff8a8d)]"
                        >
                          {evidenceError.message}
                        </div>
                      )}

                      {inspectedEvidence && (
                        <div className="space-y-2 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-card)] px-3 py-2.5 text-xs">
                          <div className="flex flex-wrap items-center gap-2 text-[11px] text-[var(--text-muted)]">
                            {typeof inspectedEvidence.revision_number === 'number' && (
                              <span className="rounded bg-[var(--bg-raised)] px-1.5 py-0.5 tabular-nums text-[var(--text-secondary)]">
                                Revision {inspectedEvidence.revision_number}
                              </span>
                            )}
                            {typeof inspectedEvidence.version_number === 'number' && (
                              <span className="rounded bg-[var(--bg-raised)] px-1.5 py-0.5 tabular-nums text-[var(--text-secondary)]">
                                v{inspectedEvidence.version_number}
                              </span>
                            )}
                            {resolvedSourceRevisionId && (
                              <span className="font-mono text-[11px] text-[var(--text-muted)]">
                                {resolvedSourceRevisionId}
                              </span>
                            )}
                            {formattedDate && (
                              <span className="tabular-nums">Saved {formattedDate}</span>
                            )}
                            {inspectedEvidence.is_historical && (
                              <span className="rounded border border-[rgba(245,166,35,0.35)] bg-[rgba(245,166,35,0.1)] px-1.5 py-0.5 text-[11px] text-[#f5a623]">
                                Historical revision
                              </span>
                            )}
                          </div>

                          {inspectedEvidence.assertions &&
                            inspectedEvidence.assertions.length > 0 && (
                              <div className="space-y-1 pt-1">
                                <div className="text-[11px] font-medium text-[var(--text-secondary)]">
                                  Linked assertions
                                </div>
                                <ul className="list-disc pl-4 space-y-1 text-[var(--text-secondary)]">
                                  {inspectedEvidence.assertions.map((assertion) => (
                                    <li key={assertion.assertion_id} className="select-text">
                                      <span>{assertion.text}</span>
                                      {assertion.verification_status && (
                                        <span className="ml-1.5 text-[10px] uppercase tracking-wide text-[var(--text-muted)]">
                                          ({assertion.verification_status})
                                        </span>
                                      )}
                                    </li>
                                  ))}
                                </ul>
                              </div>
                            )}
                        </div>
                      )}

                      {citation.claim_ids && citation.claim_ids.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
                          <span>Claims:</span>
                          {citation.claim_ids.map((claimId) => (
                            <span
                              key={claimId}
                              className="rounded bg-[var(--bg-raised)] border border-[var(--border-hairline)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-secondary)]"
                            >
                              {claimId}
                            </span>
                          ))}
                        </div>
                      )}

                      <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                        <div className="flex flex-wrap items-center gap-3 min-w-0">
                          {citation.item_id && resolvedEvidenceId && !inspectedEvidence && (
                            <button
                              type="button"
                              onClick={() =>
                                void handleInspectEvidence(cardKey, citation, resolvedEvidenceId)
                              }
                              disabled={isInspecting}
                              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] cursor-pointer disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
                            >
                              {isInspecting ? (
                                <Loader2
                                  className="w-3.5 h-3.5 animate-spin motion-reduce:animate-none"
                                  strokeWidth={2}
                                  aria-hidden="true"
                                />
                              ) : (
                                <FileSearch
                                  className="w-3.5 h-3.5"
                                  strokeWidth={2}
                                  aria-hidden="true"
                                />
                              )}
                              <span>{isInspecting ? 'Inspecting...' : 'Inspect evidence'}</span>
                            </button>
                          )}

                          {citation.source_download_url && (
                            <button
                              type="button"
                              onClick={() => void handleDownload(cardKey, citation)}
                              disabled={downloadingKey === cardKey}
                              className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] cursor-pointer disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
                            >
                              {downloadingKey === cardKey ? (
                                <Loader2
                                  className="w-3.5 h-3.5 animate-spin motion-reduce:animate-none"
                                  strokeWidth={2}
                                  aria-hidden="true"
                                />
                              ) : (
                                <Download
                                  className="w-3.5 h-3.5"
                                  strokeWidth={2}
                                  aria-hidden="true"
                                />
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
                    </>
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
