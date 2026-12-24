'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  AlertCircle,
  ArrowLeft,
  Clock,
  Download,
  ExternalLink,
  FileText,
  Globe,
  Loader2,
  PenLine,
  RefreshCw,
  Search,
  Trash2,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import { MotionDialog } from '@/components/motion/MotionDialog';
import { useElasticOverscroll } from '@/hooks/useElasticOverscroll';
import { downloadAuthenticatedSource } from '@/components/chat/CitationCardsTray';
import { deleteMemory, getMemory, listMemories, submitMemoryCorrection } from '@/lib/apiClient';
import { API_ENDPOINTS } from '@/lib/constants';
import type { MemorySummaryDTO } from '@/lib/dtos';
import { getSourceLifecycleDisplay, type SourceStateTone } from '@/lib/ingestDisplay';
import { useAuthStore } from '@/stores/authStore';
import { useUIStore } from '@/stores/uiStore';
import { cn } from '@/lib/utils';

function formatRelativeOrDate(iso?: string | null): string {
  if (!iso) return 'Recently';
  try {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return iso;
    return date.toLocaleDateString(undefined, {
      month: 'short',
      day: 'numeric',
      year: 'numeric',
    });
  } catch {
    return iso;
  }
}

function getSourceKindIcon(sourceKind: string) {
  const normalized = sourceKind.toLowerCase();
  if (normalized === 'url' || normalized === 'web') {
    return (
      <Globe
        className="w-4 h-4 text-[var(--text-muted)] shrink-0"
        strokeWidth={2}
        aria-hidden="true"
      />
    );
  }
  return (
    <FileText
      className="w-4 h-4 text-[var(--text-muted)] shrink-0"
      strokeWidth={2}
      aria-hidden="true"
    />
  );
}

function formatSourceKindLabel(sourceKind: string): string {
  switch (sourceKind.toLowerCase()) {
    case 'file':
      return 'Document';
    case 'pasted_text':
      return 'Pasted text';
    case 'manual_note':
      return 'Note';
    case 'url':
      return 'Web source';
    default:
      return sourceKind.replace(/_/g, ' ');
  }
}

function getBadgeToneClasses(tone: SourceStateTone): string {
  switch (tone) {
    case 'positive':
      return 'bg-[rgba(76,195,138,0.12)] text-[var(--semantic-positive,#4CC38A)] border-[rgba(76,195,138,0.3)]';
    case 'info':
      return 'bg-[rgba(75,131,242,0.12)] text-[var(--accent-ring,#7CA6F8)] border-[rgba(124,166,248,0.3)]';
    case 'warning':
      return 'bg-amber-500/12 text-amber-300 border-amber-500/35';
    case 'negative':
      return 'bg-[rgba(229,72,77,0.12)] text-[var(--semantic-negative-text,#ff8a8d)] border-[rgba(229,72,77,0.35)]';
    case 'neutral':
    default:
      return 'bg-[var(--bg-raised)] text-[var(--text-secondary)] border-[var(--border-hairline)]';
  }
}

function renderMemoryStatusBadges(
  item: Pick<
    MemorySummaryDTO,
    'source_state' | 'enrichment_status' | 'extraction_status' | 'partial'
  >,
) {
  const isPartial =
    item.partial === true || (item.extraction_status ?? '').toUpperCase() === 'PARTIAL';
  const stateDisplay = item.source_state
    ? getSourceLifecycleDisplay(item.source_state, item.enrichment_status)
    : null;

  if (!stateDisplay && !isPartial) return null;

  return (
    <div className="flex flex-wrap items-center gap-1.5 mt-2">
      {stateDisplay && (
        <span
          className={cn(
            'inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium',
            getBadgeToneClasses(stateDisplay.tone),
          )}
        >
          {stateDisplay.label}
        </span>
      )}
      {isPartial && (
        <span className="inline-flex items-center rounded-full border border-amber-500/35 bg-amber-500/12 px-2 py-0.5 text-[11px] font-medium text-amber-300">
          Partially extracted
        </span>
      )}
    </div>
  );
}

export function LibraryDrawer() {
  const queryClient = useQueryClient();
  const isLibraryDrawerOpen = useUIStore((state) => state.isLibraryDrawerOpen);
  const setLibraryDrawerOpen = useUIStore((state) => state.setLibraryDrawerOpen);
  const workspaceId = useAuthStore((state) => state.workspaceId);

  const [searchInput, setSearchInput] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [selectedItemId, setSelectedItemId] = useState<string | null>(null);
  const [downloadingSourceId, setDownloadingSourceId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [showCorrectionForm, setShowCorrectionForm] = useState(false);
  const [correctionTitle, setCorrectionTitle] = useState('');
  const [correctionSummary, setCorrectionSummary] = useState('');
  const [correctionTags, setCorrectionTags] = useState('');
  const [correctionText, setCorrectionText] = useState('');
  const [correctionError, setCorrectionError] = useState<string | null>(null);
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const scrollContentRef = useRef<HTMLDivElement>(null);

  useElasticOverscroll(scrollContainerRef, {
    targetRef: scrollContentRef,
    enabled: isLibraryDrawerOpen,
  });

  useEffect(() => {
    const timer = setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
    }, 250);
    return () => clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    setSelectedItemId(null);
    setConfirmDeleteId(null);
    setShowCorrectionForm(false);
    setCorrectionError(null);
  }, [workspaceId]);

  useEffect(() => {
    const handleOpenMemory = (event: Event) => {
      const custom = event as CustomEvent<{ itemId?: string }>;
      if (custom.detail?.itemId) {
        setSelectedItemId(custom.detail.itemId);
        setConfirmDeleteId(null);
        setLibraryDrawerOpen(true);
      }
    };
    window.addEventListener('wikime:open-memory', handleOpenMemory);
    return () => window.removeEventListener('wikime:open-memory', handleOpenMemory);
  }, [setLibraryDrawerOpen]);

  const handleKeyDown = useCallback(
    (e: KeyboardEvent) => {
      if (e.key === 'Escape' && isLibraryDrawerOpen) {
        setLibraryDrawerOpen(false);
      }
    },
    [isLibraryDrawerOpen, setLibraryDrawerOpen],
  );

  useEffect(() => {
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [handleKeyDown]);

  const memoriesQuery = useQuery({
    queryKey: ['memories', debouncedSearch, workspaceId],
    queryFn: ({ signal }) =>
      listMemories(
        {
          q: debouncedSearch || undefined,
          limit: 50,
        },
        signal,
      ),
    enabled: isLibraryDrawerOpen,
  });

  const detailQuery = useQuery({
    queryKey: ['memory', selectedItemId, workspaceId],
    queryFn: ({ signal }) => getMemory(selectedItemId!, signal),
    enabled: isLibraryDrawerOpen && Boolean(selectedItemId),
  });

  const deleteMutation = useMutation({
    mutationFn: (itemId: string) => deleteMemory(itemId),
    onSuccess: (_data, itemId) => {
      toast.success('Memory deleted');
      if (selectedItemId === itemId) {
        setSelectedItemId(null);
      }
      setConfirmDeleteId(null);
      void queryClient.invalidateQueries({ queryKey: ['memories'] });
      void queryClient.invalidateQueries({ queryKey: ['conflicts'] });
      void queryClient.invalidateQueries({ queryKey: ['search'] });
    },
    onError: (err) => {
      toast.error(err instanceof Error ? err.message : 'Unable to delete memory.');
    },
  });

  const correctionMutation = useMutation({
    mutationFn: (vars: {
      itemId: string;
      expectedVersionId: string;
      title?: string;
      text: string;
    }) =>
      submitMemoryCorrection(vars.itemId, {
        expected_version_id: vars.expectedVersionId,
        title: vars.title,
        text: vars.text,
      }),
    onSuccess: (_data, vars) => {
      toast.success('Correction submitted for re-analysis');
      setShowCorrectionForm(false);
      setCorrectionText('');
      setCorrectionError(null);
      void queryClient.invalidateQueries({ queryKey: ['memories'] });
      void queryClient.invalidateQueries({ queryKey: ['memory', vars.itemId] });
      void queryClient.invalidateQueries({ queryKey: ['search'] });
    },
    onError: (err) => {
      const msg = err instanceof Error ? err.message : 'Unable to submit correction.';
      setCorrectionError(msg);
      toast.error(msg);
    },
  });

  const items: MemorySummaryDTO[] = memoriesQuery.data?.items ?? [];
  const totalCount = memoriesQuery.data?.total ?? items.length;
  const detail = detailQuery.data;

  const handleDownloadSource = async (
    itemId: string,
    sourceId: string,
    downloadUrl?: string | null,
    filename?: string | null,
  ) => {
    if (downloadingSourceId) return;
    const url = downloadUrl || API_ENDPOINTS.MEMORY_SOURCE(itemId, sourceId);
    setDownloadingSourceId(sourceId);
    try {
      await downloadAuthenticatedSource(url, filename);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Unable to download source file.');
    } finally {
      setDownloadingSourceId(null);
    }
  };

  return (
    <MotionDialog
      open={isLibraryDrawerOpen}
      onOpenChange={setLibraryDrawerOpen}
      title="Knowledge Library"
      side
    >
      <aside
        role="dialog"
        aria-modal="true"
        aria-label="Knowledge Library"
        className={cn(
          'fixed top-0 left-0 bottom-0 w-[380px] h-dvh max-w-[92vw] z-50 bg-[var(--bg-rail)] border-r border-[var(--border-hairline)] flex flex-col',
        )}
      >
        {/* Header */}
        <div className="h-14 px-4 border-b border-[var(--border-hairline)] flex items-center justify-between gap-2 shrink-0">
          <div className="flex items-center gap-2 min-w-0">
            {selectedItemId && (
              <button
                type="button"
                onClick={() => {
                  setSelectedItemId(null);
                  setConfirmDeleteId(null);
                }}
                aria-label="Back to saved memories"
                className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] shrink-0"
              >
                <ArrowLeft className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
              </button>
            )}
            <h2 className="text-base font-medium text-[var(--text-primary)] truncate">
              {selectedItemId ? 'Memory detail' : 'Knowledge library'}
            </h2>
            {!selectedItemId && (
              <span className="font-sans text-xs text-[var(--text-muted)] tabular-nums shrink-0">
                {totalCount} {totalCount === 1 ? 'item' : 'items'}
              </span>
            )}
          </div>
          <button
            type="button"
            onClick={() => setLibraryDrawerOpen(false)}
            className="h-8 w-8 flex items-center justify-center rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-raised)] transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)] shrink-0"
            aria-label="Close Knowledge Library"
          >
            <X className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
          </button>
        </div>

        {/* Search input in list view */}
        {!selectedItemId && (
          <div className="px-4 py-3 border-b border-[var(--border-hairline)] shrink-0">
            <div className="relative">
              <Search
                className="w-4 h-4 text-[var(--text-muted)] absolute left-3 top-1/2 -translate-y-1/2"
                strokeWidth={2}
                aria-hidden="true"
              />
              <input
                type="text"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="Filter saved memories"
                aria-label="Filter saved memories"
                className="w-full h-9 pl-9 pr-8 rounded-lg bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring)]"
              />
              {searchInput && (
                <button
                  type="button"
                  onClick={() => setSearchInput('')}
                  aria-label="Clear filter"
                  className="absolute right-2 top-1/2 -translate-y-1/2 text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <X className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                </button>
              )}
            </div>
          </div>
        )}

        {/* Body */}
        <div ref={scrollContainerRef} className="flex-1 overflow-y-auto p-4">
          <div ref={scrollContentRef} className="space-y-3">
            {selectedItemId ? (
              detailQuery.isLoading ? (
                <div className="py-12 flex flex-col items-center gap-2 text-xs text-[var(--text-muted)]">
                  <Loader2 className="w-5 h-5 animate-spin" strokeWidth={2} aria-hidden="true" />
                  <span>Loading memory details...</span>
                </div>
              ) : detailQuery.isError ? (
                <div
                  role="alert"
                  className="rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] p-4 space-y-3 text-xs"
                >
                  <div className="flex items-start gap-2 text-[var(--semantic-negative-text,#ff8a8d)]">
                    <AlertCircle
                      className="w-4 h-4 shrink-0 mt-0.5"
                      strokeWidth={2}
                      aria-hidden="true"
                    />
                    <span>
                      {detailQuery.error instanceof Error
                        ? detailQuery.error.message
                        : 'Unable to load memory details.'}
                    </span>
                  </div>
                  <button
                    type="button"
                    onClick={() => void detailQuery.refetch()}
                    className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--text-primary)] cursor-pointer"
                  >
                    <RefreshCw className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                    <span>Retry</span>
                  </button>
                </div>
              ) : detail ? (
                <div className="space-y-4">
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-2 text-xs text-[var(--text-muted)]">
                      {getSourceKindIcon(detail.source_kind)}
                      <span>{formatSourceKindLabel(detail.source_kind)}</span>
                      <span className="font-sans tabular-nums">v{detail.version_number}</span>
                    </div>
                    <h3 className="text-base font-medium text-[var(--text-primary)] leading-snug">
                      {detail.title}
                    </h3>
                    {renderMemoryStatusBadges(detail)}
                    <p className="text-xs text-[var(--text-muted)] font-sans tabular-nums">
                      Updated {formatRelativeOrDate(detail.updated_at)} · {detail.chunks_count}{' '}
                      chunks
                    </p>
                  </div>

                  {detail.summary && (
                    <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-3 text-xs leading-relaxed text-[var(--text-secondary)]">
                      {detail.summary}
                    </div>
                  )}

                  {(detail.topics.length > 0 || detail.entities.length > 0) && (
                    <div className="flex flex-wrap gap-1.5">
                      {detail.topics.map((topic) => (
                        <span
                          key={`topic-${topic}`}
                          className="rounded-full bg-[var(--bg-raised)] border border-[var(--border-hairline)] px-2.5 py-0.5 text-[11px] text-[var(--text-secondary)]"
                        >
                          {topic}
                        </span>
                      ))}
                      {detail.entities.map((entity) => (
                        <span
                          key={`entity-${entity}`}
                          className="rounded-full bg-[var(--bg-card)] border border-[var(--border-hairline)] px-2.5 py-0.5 text-[11px] font-sans tabular-nums text-[var(--text-muted)]"
                        >
                          {entity}
                        </span>
                      ))}
                    </div>
                  )}

                  {detail.claims && detail.claims.length > 0 && (
                    <div className="space-y-1.5">
                      <h4 className="text-xs font-medium text-[var(--text-secondary)]">
                        Extracted claims
                      </h4>
                      <ul className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-3 space-y-1.5 list-disc pl-6 text-xs text-[var(--text-secondary)]">
                        {detail.claims.map((claim, idx) => (
                          <li key={idx}>{claim}</li>
                        ))}
                      </ul>
                    </div>
                  )}

                  {detail.extracted_text && (
                    <div className="space-y-1.5">
                      <h4 className="text-xs font-medium text-[var(--text-secondary)]">
                        Extracted preview
                      </h4>
                      <div className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-3 text-xs text-[var(--text-secondary)] whitespace-pre-wrap max-h-48 overflow-y-auto font-sans leading-relaxed select-text">
                        {detail.extracted_text}
                      </div>
                    </div>
                  )}

                  {detail.sources && detail.sources.length > 0 && (
                    <div className="space-y-2">
                      <h4 className="text-xs font-medium text-[var(--text-secondary)]">Sources</h4>
                      <ul className="space-y-2">
                        {detail.sources.map((src) => {
                          const sourceId = src.source_id || src.id || '';
                          const canDownload = Boolean(
                            src.download_url || (src.source_kind === 'file' && sourceId),
                          );
                          return (
                            <li
                              key={sourceId || src.original_filename || 'src'}
                              className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-3 flex items-center justify-between gap-2 text-xs"
                            >
                              <div className="min-w-0">
                                <p className="font-medium text-[var(--text-primary)] truncate">
                                  {src.original_filename || 'Pasted text'}
                                </p>
                                <p className="font-sans tabular-nums text-[11px] text-[var(--text-muted)]">
                                  {[
                                    src.page_count != null ? `${src.page_count} pages` : null,
                                    src.char_count != null
                                      ? `${src.char_count.toLocaleString()} chars`
                                      : null,
                                  ]
                                    .filter(Boolean)
                                    .join(' · ') || src.extraction_status}
                                </p>
                              </div>
                              {canDownload && sourceId && (
                                <button
                                  type="button"
                                  disabled={downloadingSourceId === sourceId}
                                  onClick={() =>
                                    void handleDownloadSource(
                                      detail.item_id,
                                      sourceId,
                                      src.download_url,
                                      src.original_filename,
                                    )
                                  }
                                  className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] px-2.5 py-1 text-xs text-[var(--text-primary)] cursor-pointer disabled:opacity-50 shrink-0"
                                >
                                  {downloadingSourceId === sourceId ? (
                                    <Loader2
                                      className="w-3.5 h-3.5 animate-spin"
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
                                  <span>Download</span>
                                </button>
                              )}
                            </li>
                          );
                        })}
                      </ul>
                    </div>
                  )}

                  {detail.canonical_url && (
                    <a
                      href={detail.canonical_url}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex items-center gap-1.5 text-xs text-[var(--accent-ring)] hover:underline underline-offset-4"
                    >
                      <ExternalLink className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                      <span className="truncate max-w-[280px]">{detail.canonical_url}</span>
                    </a>
                  )}

                  {/* Inline Correction Form */}
                  <div className="pt-3 border-t border-[var(--border-hairline)] space-y-2.5">
                    {!showCorrectionForm ? (
                      <button
                        type="button"
                        onClick={() => {
                          setCorrectionTitle(detail.title);
                          setCorrectionSummary(detail.summary ?? '');
                          setCorrectionTags((detail.tags ?? detail.topics ?? []).join(', '));
                          setCorrectionText('');
                          setCorrectionError(null);
                          setShowCorrectionForm(true);
                        }}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] cursor-pointer"
                      >
                        <PenLine className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                        <span>Edit / Submit correction</span>
                      </button>
                    ) : (
                      <form
                        onSubmit={(e) => {
                          e.preventDefault();
                          const trimmedNote = correctionText.trim();
                          const trimmedSummary = correctionSummary.trim();
                          const trimmedTags = correctionTags
                            .split(',')
                            .map((t) => t.trim())
                            .filter(Boolean);
                          const parts: string[] = [];
                          if (trimmedNote) parts.push(trimmedNote);
                          if (trimmedSummary && trimmedSummary !== (detail.summary ?? '').trim()) {
                            parts.push(`Summary: ${trimmedSummary}`);
                          }
                          if (trimmedTags.length > 0) {
                            const existingTags = (detail.tags ?? detail.topics ?? []).join(', ');
                            if (trimmedTags.join(', ') !== existingTags) {
                              parts.push(`Tags: ${trimmedTags.join(', ')}`);
                            }
                          }
                          const finalText = parts.join('\n\n');
                          if (!finalText) {
                            setCorrectionError('Please enter a correction or edit summary/tags.');
                            return;
                          }
                          setCorrectionError(null);
                          correctionMutation.mutate({
                            itemId: detail.item_id,
                            expectedVersionId: detail.current_version_id || detail.item_id,
                            title: correctionTitle.trim() || undefined,
                            text: finalText,
                          });
                        }}
                        className="rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-3 space-y-2.5 text-xs"
                      >
                        <div className="space-y-1">
                          <label
                            htmlFor="memory-correction-title"
                            className="block font-medium text-[var(--text-secondary)]"
                          >
                            Title
                          </label>
                          <input
                            id="memory-correction-title"
                            type="text"
                            value={correctionTitle}
                            onChange={(e) => setCorrectionTitle(e.target.value)}
                            className="w-full rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-2.5 py-1.5 text-xs text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring)]"
                          />
                        </div>
                        <div className="space-y-1">
                          <label
                            htmlFor="memory-correction-summary"
                            className="block font-medium text-[var(--text-secondary)]"
                          >
                            Summary
                          </label>
                          <textarea
                            id="memory-correction-summary"
                            rows={2}
                            value={correctionSummary}
                            onChange={(e) => setCorrectionSummary(e.target.value)}
                            className="w-full rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-2.5 py-1.5 text-xs text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring)]"
                          />
                        </div>
                        <div className="space-y-1">
                          <label
                            htmlFor="memory-correction-tags"
                            className="block font-medium text-[var(--text-secondary)]"
                          >
                            Tags (comma-separated)
                          </label>
                          <input
                            id="memory-correction-tags"
                            type="text"
                            value={correctionTags}
                            onChange={(e) => setCorrectionTags(e.target.value)}
                            placeholder="postgres, indexing"
                            className="w-full rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-2.5 py-1.5 text-xs text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring)]"
                          />
                        </div>
                        <div className="space-y-1">
                          <label
                            htmlFor="memory-correction-text"
                            className="block font-medium text-[var(--text-secondary)]"
                          >
                            Correction
                          </label>
                          <textarea
                            id="memory-correction-text"
                            rows={3}
                            value={correctionText}
                            onChange={(e) => setCorrectionText(e.target.value)}
                            placeholder="Describe what should be corrected..."
                            className="w-full rounded-lg border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-2.5 py-1.5 text-xs text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent-ring)]"
                          />
                        </div>
                        {correctionError && (
                          <p role="alert" className="text-[var(--semantic-negative-text,#ff8a8d)]">
                            {correctionError}
                          </p>
                        )}
                        <div className="flex items-center gap-2">
                          <button
                            type="submit"
                            disabled={correctionMutation.isPending}
                            className="rounded-lg px-3 py-1.5 font-medium bg-[var(--btn-primary-bg,#EDEDED)] text-[var(--btn-primary-ink,#141415)] cursor-pointer disabled:opacity-50"
                          >
                            {correctionMutation.isPending ? 'Submitting...' : 'Submit correction'}
                          </button>
                          <button
                            type="button"
                            disabled={correctionMutation.isPending}
                            onClick={() => {
                              setShowCorrectionForm(false);
                              setCorrectionError(null);
                            }}
                            className="rounded-lg px-3 py-1.5 border border-[var(--border-hairline)] text-[var(--text-secondary)] cursor-pointer disabled:opacity-50"
                          >
                            Cancel
                          </button>
                        </div>
                      </form>
                    )}
                  </div>

                  {/* Delete action */}
                  <div className="pt-3 border-t border-[var(--border-hairline)]">
                    {confirmDeleteId === detail.item_id ? (
                      <div className="flex items-center justify-between gap-2 rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.08)] p-3 text-xs">
                        <span className="text-[var(--semantic-negative-text,#ff8a8d)]">
                          Delete this saved memory?
                        </span>
                        <div className="flex items-center gap-2">
                          <button
                            type="button"
                            onClick={() => setConfirmDeleteId(null)}
                            disabled={deleteMutation.isPending}
                            className="rounded-lg px-2.5 py-1 border border-[var(--border-hairline)] text-[var(--text-secondary)] cursor-pointer"
                          >
                            Cancel
                          </button>
                          <button
                            type="button"
                            disabled={deleteMutation.isPending}
                            onClick={() => deleteMutation.mutate(detail.item_id)}
                            className="rounded-lg px-2.5 py-1 bg-[var(--semantic-negative,#E5484D)] text-white font-medium cursor-pointer disabled:opacity-50"
                          >
                            {deleteMutation.isPending ? 'Deleting...' : 'Confirm delete'}
                          </button>
                        </div>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteId(detail.item_id)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--semantic-negative-border,rgba(229,72,77,0.35))] bg-[var(--semantic-negative-soft,rgba(229,72,77,0.08))] px-3 py-1.5 text-xs font-medium text-[var(--semantic-negative-text,#ff8a8d)] cursor-pointer"
                      >
                        <Trash2 className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                        <span>Delete memory</span>
                      </button>
                    )}
                  </div>
                </div>
              ) : null
            ) : memoriesQuery.isLoading ? (
              <div className="py-12 flex flex-col items-center gap-2 text-xs text-[var(--text-muted)]">
                <Loader2 className="w-5 h-5 animate-spin" strokeWidth={2} aria-hidden="true" />
                <span>Loading saved memories...</span>
              </div>
            ) : memoriesQuery.isError ? (
              <div
                role="alert"
                className="rounded-xl border border-[rgba(229,72,77,0.4)] bg-[rgba(229,72,77,0.1)] p-4 space-y-3 text-xs"
              >
                <div className="flex items-start gap-2 text-[var(--semantic-negative-text,#ff8a8d)]">
                  <AlertCircle
                    className="w-4 h-4 shrink-0 mt-0.5"
                    strokeWidth={2}
                    aria-hidden="true"
                  />
                  <span>
                    {memoriesQuery.error instanceof Error
                      ? memoriesQuery.error.message
                      : 'Unable to load saved memories.'}
                  </span>
                </div>
                <button
                  type="button"
                  onClick={() => void memoriesQuery.refetch()}
                  className="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 bg-[var(--bg-raised)] border border-[var(--border-hairline)] text-[var(--text-primary)] cursor-pointer"
                >
                  <RefreshCw className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                  <span>Retry</span>
                </button>
              </div>
            ) : items.length === 0 ? (
              <div className="wm-empty-enter py-14 text-center space-y-2 text-xs text-[var(--text-muted)]">
                <FileText
                  className="w-5 h-5 mx-auto text-[var(--text-muted)]"
                  strokeWidth={2}
                  aria-hidden="true"
                />
                <p className="text-sm font-medium text-[var(--text-secondary)]">
                  {debouncedSearch ? 'No matching memories.' : 'No saved memories yet.'}
                </p>
                <p>
                  {debouncedSearch
                    ? 'Try a different keyword or clear the filter.'
                    : 'Upload a file or paste notes in Upload mode to build your knowledge library.'}
                </p>
              </div>
            ) : (
              items.map((item) => (
                <button
                  key={item.item_id}
                  type="button"
                  onClick={() => {
                    setSelectedItemId(item.item_id);
                    setConfirmDeleteId(null);
                  }}
                  className="w-full text-left rounded-xl bg-[var(--bg-card)] hover:bg-[var(--bg-raised)] border border-[var(--border-hairline)] hover:border-[var(--border-strong)] p-4 transition-[color,background-color,border-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none group cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
                >
                  <div className="flex items-center justify-between gap-2 text-xs text-[var(--text-secondary)] mb-2">
                    <span className="inline-flex items-center gap-1.5">
                      {getSourceKindIcon(item.source_kind)}
                      <span className="font-medium">{formatSourceKindLabel(item.source_kind)}</span>
                    </span>
                    <span className="font-sans tabular-nums text-[11px] text-[var(--text-muted)]">
                      v{item.version_number}
                    </span>
                  </div>

                  <h3 className="text-sm font-medium text-[var(--text-primary)] leading-snug line-clamp-2">
                    {item.title}
                  </h3>

                  {renderMemoryStatusBadges(item)}

                  {item.summary && (
                    <p className="text-xs text-[var(--text-secondary)] line-clamp-2 mt-2 leading-relaxed">
                      {item.summary}
                    </p>
                  )}

                  {item.topics.length > 0 && (
                    <p className="mt-3 text-xs font-sans tabular-nums text-[var(--text-muted)] truncate">
                      {item.topics.join(' · ')}
                    </p>
                  )}

                  <div className="flex items-center justify-between gap-2 mt-3 pt-3 border-t border-[var(--border-hairline)] text-xs text-[var(--text-muted)]">
                    <span className="font-sans tabular-nums truncate">
                      {item.chunks_count !== undefined
                        ? `${item.chunks_count} chunks`
                        : item.lifecycle_status}
                    </span>
                    <div className="flex items-center gap-1.5 shrink-0 tabular-nums">
                      <Clock
                        className="w-3.5 h-3.5 text-[var(--text-muted)]"
                        strokeWidth={2}
                        aria-hidden="true"
                      />
                      <span>{formatRelativeOrDate(item.updated_at)}</span>
                    </div>
                  </div>
                </button>
              ))
            )}
          </div>
        </div>

        {/* Footer */}
        <div className="px-4 py-3 border-t border-[var(--border-hairline)] bg-[var(--bg-rail)] text-xs text-[var(--text-muted)] flex items-center justify-between gap-2">
          <span>Workspace memory index</span>
          <span className="font-sans tabular-nums text-[var(--text-muted)]">WikiMe</span>
        </div>
      </aside>
    </MotionDialog>
  );
}

export default LibraryDrawer;
