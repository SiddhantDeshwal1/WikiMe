'use client';

import React, { useRef, useState } from 'react';
import Link from 'next/link';
import {
  AlertCircle,
  ArrowUpRight,
  CheckCircle2,
  Download,
  FileText,
  Loader2,
  Upload,
  X,
} from 'lucide-react';
import { toast } from 'sonner';
import { ApiError, listConversations, listMemories, submitIngest } from '@/lib/apiClient';
import { formatFileSize, validateIngestFilesPartial } from '@/lib/commands';
import { INGEST_LIMITS } from '@/lib/constants';
import { getIngestDisplay } from '@/lib/ingestDisplay';
import type { IngestDraftDTO, IngestSubmitResponseDTO } from '@/lib/dtos';
import { cn } from '@/lib/utils';
import { useAuthStore } from '@/stores/authStore';
import { useIngestStore } from '@/stores/ingestStore';

const cardClass =
  'rounded-2xl border border-[var(--border-hairline)] bg-[var(--bg-card)] p-5 sm:p-6';

const focusRingClass =
  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]';

interface ExportSummary {
  filename: string;
  memoriesCount: number;
  memoriesTotal: number;
  conversationsCount: number;
}

interface UploadSummary {
  response: IngestSubmitResponseDTO;
  fileCount: number;
}

function downloadJsonBundle(filename: string, payload: unknown): void {
  const json = JSON.stringify(payload, null, 2);
  const blob = new Blob([json], { type: 'application/json' });
  const objectUrl = URL.createObjectURL(blob);
  try {
    const anchor = document.createElement('a');
    anchor.href = objectUrl;
    anchor.download = filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

/**
 * `/settings/data` view for exporting workspace memories & conversations
 * and importing `.txt`, `.md`, `.markdown`, `.pdf`, or `.docx` files.
 */
export function DataTransferView() {
  const workspaceId = useAuthStore((s) => s.workspaceId);
  const workspaceName = useAuthStore((s) => s.workspaceName) || 'Personal';

  const upsertDraft = useIngestStore((s) => s.upsertDraft);
  const setActiveDraftId = useIngestStore((s) => s.setActiveDraftId);

  const fileInputRef = useRef<HTMLInputElement>(null);

  const [isExporting, setIsExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportSummary, setExportSummary] = useState<ExportSummary | null>(null);

  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);
  const [isUploading, setIsUploading] = useState(false);
  const [uploadSummary, setUploadSummary] = useState<UploadSummary | null>(null);

  const handleExport = async () => {
    if (isExporting) return;
    setIsExporting(true);
    setExportError(null);

    try {
      const [memoriesResponse, conversations] = await Promise.all([
        listMemories({ limit: 100 }),
        listConversations(),
      ]);

      const exportedAt = new Date().toISOString();
      const dateStamp = exportedAt.slice(0, 10);
      const filename = `wikime-export-${dateStamp}.json`;

      const bundle = {
        exported_at: exportedAt,
        workspace: {
          id: workspaceId,
          name: workspaceName,
        },
        counts: {
          memories: memoriesResponse.items.length,
          memories_total: memoriesResponse.total,
          conversations: conversations.length,
        },
        memories: memoriesResponse.items,
        conversations,
      };

      downloadJsonBundle(filename, bundle);

      const summary: ExportSummary = {
        filename,
        memoriesCount: memoriesResponse.items.length,
        memoriesTotal: memoriesResponse.total,
        conversationsCount: conversations.length,
      };
      setExportSummary(summary);

      const memoryCountLabel =
        summary.memoriesTotal > summary.memoriesCount
          ? `${summary.memoriesCount} of ${summary.memoriesTotal} memories`
          : `${summary.memoriesCount} ${summary.memoriesCount === 1 ? 'memory' : 'memories'}`;
      const chatCountLabel = `${summary.conversationsCount} ${summary.conversationsCount === 1 ? 'conversation' : 'conversations'}`;
      toast.success(`Exported ${memoryCountLabel} and ${chatCountLabel}.`);
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : 'Unable to export workspace data. Please try again.';
      setExportError(message);
      toast.error(message);
    } finally {
      setIsExporting(false);
    }
  };

  const handleAddFiles = (incoming: FileList | File[] | null) => {
    if (!incoming || incoming.length === 0) return;
    const filesArray = Array.from(incoming);
    const result = validateIngestFilesPartial(filesArray, selectedFiles);
    if (result.rejected.length > 0) {
      const msg = result.rejected.map((item) => item.reason).join(' ');
      setImportError(msg);
      toast.error(msg);
    } else {
      setImportError(null);
    }
    if (result.accepted.length > 0) {
      setUploadSummary(null);
      setSelectedFiles(result.accepted);
    }
  };

  const handleRemoveFile = (index: number) => {
    setSelectedFiles((prev) => prev.filter((_, idx) => idx !== index));
    setImportError(null);
  };

  const handleUpload = async () => {
    if (selectedFiles.length === 0 || isUploading) return;

    setImportError(null);
    setIsUploading(true);
    try {
      const response = await submitIngest({ files: selectedFiles });
      const now = new Date().toISOString();
      const initialDraft: IngestDraftDTO = {
        ingest_id: response.ingest_id,
        status: response.status,
        review_revision: response.review_revision,
        title: null,
        summary: null,
        topics: [],
        entities: [],
        claims: [],
        sources: selectedFiles.map((file, idx) => ({
          source_id: `pending_${idx}_${file.name}`,
          source_kind: 'file',
          original_filename: file.name,
          byte_size: file.size,
          page_count: null,
          char_count: null,
          extraction_status: 'PENDING',
        })),
        extracted_text_preview: null,
        warnings: [],
        conflicts: [],
        failure: null,
        created_at: now,
        updated_at: now,
      };
      upsertDraft(initialDraft);
      setActiveDraftId(response.ingest_id);

      setUploadSummary({ response, fileCount: selectedFiles.length });
      setSelectedFiles([]);
      toast.success(response.message || 'Files accepted for ingestion.');
    } catch (err) {
      const message =
        err instanceof ApiError
          ? err.message
          : 'Unable to upload files right now. Please try again.';
      setImportError(message);
      toast.error(message);
    } finally {
      setIsUploading(false);
    }
  };

  return (
    <div className="min-h-full bg-[var(--bg-page)] text-[var(--text-primary)] font-sans">
      <div className="max-w-4xl mx-auto px-4 sm:px-6 py-8 space-y-6">
        <header className="space-y-1 pb-2 border-b border-[var(--border-hairline)]">
          <h1 className="text-[28px] leading-[1.15] font-medium tracking-[-0.02em] text-[var(--text-primary)]">
            Export / import data
          </h1>
          <p className="text-sm text-[var(--text-secondary)]">
            Download a JSON snapshot of your workspace or import documents into your ingestion
            queue.
          </p>
        </header>

        {/* Export Workspace Data */}
        <section aria-labelledby="data-export-heading" className={cardClass}>
          <div className="flex items-center gap-2.5 pb-4 border-b border-[var(--border-hairline)]">
            <Download
              className="w-4 h-4 text-[var(--text-secondary)]"
              strokeWidth={2}
              aria-hidden="true"
            />
            <h2
              id="data-export-heading"
              className="text-base font-medium text-[var(--text-primary)]"
            >
              Export workspace data
            </h2>
          </div>

          <div className="pt-4 space-y-4">
            <p className="text-sm text-[var(--text-secondary)]">
              Exports up to 100 saved memories and your conversation index for{' '}
              <span className="font-medium text-[var(--text-primary)]">{workspaceName}</span> as a
              JSON bundle.
            </p>

            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                onClick={() => {
                  void handleExport();
                }}
                disabled={isExporting}
                className={cn(
                  'inline-flex items-center justify-center gap-2 h-10 rounded-xl bg-[var(--btn-primary-bg)] px-4 text-sm font-medium text-[var(--btn-primary-ink)] shadow-[inset_0_1px_0_rgba(255,255,255,0.22)] cursor-pointer',
                  'hover:bg-[var(--btn-primary-hover)] transition-[color,background-color,opacity] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
                  focusRingClass,
                  'disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-[var(--btn-primary-bg)]',
                )}
              >
                {isExporting ? (
                  <Loader2
                    className="w-4 h-4 animate-spin motion-reduce:animate-none"
                    strokeWidth={2}
                    aria-hidden="true"
                  />
                ) : (
                  <Download className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
                )}
                <span>{isExporting ? 'Exporting' : 'Export JSON'}</span>
              </button>
            </div>

            {exportError && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-xl border border-[var(--semantic-negative-border)] bg-[var(--semantic-negative-soft)] px-3.5 py-2.5 text-xs text-[var(--semantic-negative-text)]"
              >
                <AlertCircle
                  className="w-4 h-4 shrink-0 mt-0.5"
                  strokeWidth={2}
                  aria-hidden="true"
                />
                <span>{exportError}</span>
              </div>
            )}

            {exportSummary && (
              <div
                role="status"
                className="flex items-start gap-2.5 rounded-xl border border-[var(--semantic-positive-border)] bg-[var(--semantic-positive-soft)] px-3.5 py-2.5 text-xs text-[var(--text-primary)]"
              >
                <CheckCircle2
                  className="w-4 h-4 shrink-0 mt-0.5 text-[var(--semantic-positive)]"
                  strokeWidth={2}
                  aria-hidden="true"
                />
                <div className="space-y-0.5 tabular-nums">
                  <p className="font-medium">Downloaded {exportSummary.filename}</p>
                  <p className="text-[var(--text-secondary)]">
                    Included {exportSummary.memoriesCount}
                    {exportSummary.memoriesTotal > exportSummary.memoriesCount
                      ? ` of ${exportSummary.memoriesTotal}`
                      : ''}{' '}
                    {exportSummary.memoriesCount === 1 ? 'memory' : 'memories'} and{' '}
                    {exportSummary.conversationsCount}{' '}
                    {exportSummary.conversationsCount === 1 ? 'conversation' : 'conversations'}.
                  </p>
                </div>
              </div>
            )}
          </div>
        </section>

        {/* Import Documents & Notes */}
        <section aria-labelledby="data-import-heading" className={cardClass}>
          <div className="flex items-center gap-2.5 pb-4 border-b border-[var(--border-hairline)]">
            <Upload
              className="w-4 h-4 text-[var(--text-secondary)]"
              strokeWidth={2}
              aria-hidden="true"
            />
            <h2
              id="data-import-heading"
              className="text-base font-medium text-[var(--text-primary)]"
            >
              Import documents &amp; notes
            </h2>
          </div>

          <div className="pt-4 space-y-4">
            <p className="text-xs text-[var(--text-secondary)] tabular-nums">
              Up to {INGEST_LIMITS.MAX_FILES} files per batch · 10 MiB per file · 25 MiB total ·
              PDF, DOCX, Markdown, TXT, code/config/text files, Dockerfile, and Makefile
            </p>

            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept={INGEST_LIMITS.ACCEPT_ATTR}
              aria-label="Choose documents or notes to import"
              className="sr-only"
              onChange={(event) => {
                handleAddFiles(event.target.files);
                event.target.value = '';
              }}
            />

            <button
              type="button"
              onClick={() => fileInputRef.current?.click()}
              onDragOver={(event) => {
                event.preventDefault();
                setIsDragging(true);
              }}
              onDragLeave={() => setIsDragging(false)}
              onDrop={(event) => {
                event.preventDefault();
                setIsDragging(false);
                handleAddFiles(event.dataTransfer.files);
              }}
              className={cn(
                'w-full rounded-xl border border-dashed px-4 py-6 text-center cursor-pointer',
                'transition-[border-color,background-color] duration-150 motion-reduce:transition-none',
                focusRingClass,
                isDragging
                  ? 'border-[var(--accent-border)] bg-[var(--accent-soft)]'
                  : 'border-[var(--border-strong)] bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)]',
              )}
            >
              <div className="flex flex-col items-center gap-2">
                <Upload
                  className="w-5 h-5 text-[var(--text-secondary)]"
                  strokeWidth={2}
                  aria-hidden="true"
                />
                <span className="text-sm font-medium text-[var(--text-primary)]">
                  Select files or drop them here
                </span>
                <span className="text-xs text-[var(--text-muted)]">
                  Supports PDF, DOCX, Markdown, TXT, code/config/text files, Dockerfile, and
                  Makefile
                </span>
              </div>
            </button>

            {selectedFiles.length > 0 && (
              <div className="space-y-3">
                <ul
                  aria-label="Selected files for import"
                  className="divide-y divide-[var(--border-hairline)] rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-raised)]"
                >
                  {selectedFiles.map((file, idx) => (
                    <li
                      key={`${file.name}-${file.size}-${file.lastModified}`}
                      className="flex items-center justify-between gap-3 px-3.5 py-2.5 text-xs"
                    >
                      <div className="flex items-center gap-2.5 min-w-0">
                        <FileText
                          className="w-4 h-4 shrink-0 text-[var(--text-secondary)]"
                          strokeWidth={2}
                          aria-hidden="true"
                        />
                        <span className="truncate font-medium text-[var(--text-primary)]">
                          {file.name}
                        </span>
                        <span className="shrink-0 text-[var(--text-muted)] tabular-nums">
                          {formatFileSize(file.size)}
                        </span>
                      </div>
                      <button
                        type="button"
                        aria-label={`Remove ${file.name}`}
                        disabled={isUploading}
                        onClick={() => handleRemoveFile(idx)}
                        className={cn(
                          'rounded-md p-1 text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer',
                          focusRingClass,
                          'disabled:opacity-50 disabled:cursor-not-allowed',
                        )}
                      >
                        <X className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                      </button>
                    </li>
                  ))}
                </ul>

                <div className="flex items-center justify-end gap-2">
                  <button
                    type="button"
                    disabled={isUploading}
                    onClick={() => {
                      setSelectedFiles([]);
                      setImportError(null);
                    }}
                    className={cn(
                      'h-9 rounded-xl border border-[var(--border-hairline)] bg-[var(--bg-raised)] px-3.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer',
                      'transition-[color,background-color] duration-150 motion-reduce:transition-none',
                      focusRingClass,
                      'disabled:opacity-50 disabled:cursor-not-allowed',
                    )}
                  >
                    Clear
                  </button>
                  <button
                    type="button"
                    disabled={isUploading}
                    onClick={() => {
                      void handleUpload();
                    }}
                    className={cn(
                      'inline-flex items-center justify-center gap-2 h-9 rounded-xl bg-[var(--btn-primary-bg)] px-4 text-xs font-medium text-[var(--btn-primary-ink)] shadow-[inset_0_1px_0_rgba(255,255,255,0.22)] cursor-pointer',
                      'hover:bg-[var(--btn-primary-hover)] transition-[color,background-color,opacity] duration-150 motion-reduce:transition-none',
                      focusRingClass,
                      'disabled:opacity-50 disabled:cursor-not-allowed',
                    )}
                  >
                    {isUploading ? (
                      <Loader2
                        className="w-4 h-4 animate-spin motion-reduce:animate-none"
                        strokeWidth={2}
                        aria-hidden="true"
                      />
                    ) : (
                      <Upload className="w-4 h-4" strokeWidth={2} aria-hidden="true" />
                    )}
                    <span>{isUploading ? 'Uploading' : 'Upload to queue'}</span>
                  </button>
                </div>
              </div>
            )}

            {importError && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-xl border border-[var(--semantic-negative-border)] bg-[var(--semantic-negative-soft)] px-3.5 py-2.5 text-xs text-[var(--semantic-negative-text)]"
              >
                <AlertCircle
                  className="w-4 h-4 shrink-0 mt-0.5"
                  strokeWidth={2}
                  aria-hidden="true"
                />
                <span>{importError}</span>
              </div>
            )}

            {uploadSummary && (
              <div
                role="status"
                className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3 rounded-xl border border-[var(--semantic-positive-border)] bg-[var(--semantic-positive-soft)] px-3.5 py-3 text-xs text-[var(--text-primary)]"
              >
                <div className="flex items-start gap-2.5">
                  <CheckCircle2
                    className="w-4 h-4 shrink-0 mt-0.5 text-[var(--semantic-positive)]"
                    strokeWidth={2}
                    aria-hidden="true"
                  />
                  <div className="space-y-0.5">
                    <p className="font-medium">
                      {uploadSummary.response.message ||
                        `Accepted ${uploadSummary.fileCount} file(s) for processing.`}
                    </p>
                    <p className="text-[var(--text-secondary)] tabular-nums">
                      Status:{' '}
                      {
                        getIngestDisplay({
                          status: uploadSummary.response.status,
                          display_stage: uploadSummary.response.display_stage,
                          display_message: uploadSummary.response.display_message,
                          failure: null,
                        }).displayStage
                      }{' '}
                      · Batch{' '}
                      {uploadSummary.fileCount === 1
                        ? '1 file'
                        : `${uploadSummary.fileCount} files`}
                    </p>
                  </div>
                </div>

                <Link
                  href="/chat"
                  prefetch
                  className={cn(
                    'inline-flex items-center gap-1.5 self-start sm:self-auto shrink-0 rounded-lg border border-[var(--border-strong)] bg-[var(--bg-card)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)]',
                    'transition-[color,background-color] duration-150 motion-reduce:transition-none',
                    focusRingClass,
                  )}
                >
                  <span>Review draft in Chat</span>
                  <ArrowUpRight className="w-3.5 h-3.5" strokeWidth={2} aria-hidden="true" />
                </Link>
              </div>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}

export default DataTransferView;
