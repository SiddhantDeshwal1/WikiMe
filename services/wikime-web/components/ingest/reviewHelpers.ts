import type {
  ExtractionWarningDTO,
  IngestConflictAction,
  IngestConflictDTO,
  IngestDraftDTO,
  IngestSourceDTO,
} from '@/lib/dtos';
import type { SourceStateTone } from '@/lib/ingestDisplay';

export const CONFLICT_BUTTONS: { action: IngestConflictAction; label: string }[] = [
  { action: 'KEEP_BOTH', label: 'Keep both' },
  { action: 'REPLACE_EXISTING', label: 'Replace existing' },
  { action: 'MERGE', label: 'Merge' },
  { action: 'DISCARD_NEW', label: 'Discard new' },
];

export function isMandatoryPendingConflict(conflict: IngestConflictDTO): boolean {
  if (conflict.resolution_status !== 'PENDING') {
    return false;
  }
  return (
    conflict.requires_resolution ||
    conflict.similarity_score >= 0.9 ||
    conflict.match_kind === 'EXACT_HASH_DUPLICATE'
  );
}

export function formatMatchKind(matchKind: string): string {
  switch (matchKind) {
    case 'EXACT_HASH_DUPLICATE':
      return 'Exact hash duplicate';
    case 'CONTRADICTION':
      return 'Potential contradiction';
    case 'HIGH_SIMILARITY':
      return 'High similarity';
    default:
      return matchKind.replace(/_/g, ' ').toLowerCase();
  }
}

export function getSourceFileTypeBadge(src: IngestSourceDTO): string {
  if (src.source_kind === 'pasted_text' && !src.original_filename) {
    return 'NOTE';
  }
  const filename = src.original_filename?.trim();
  if (filename) {
    const base = filename.split(/[\\/]/).pop() ?? filename;
    const lowerBase = base.toLowerCase();
    if (lowerBase === 'dockerfile') return 'DOCKERFILE';
    if (lowerBase === 'makefile') return 'MAKEFILE';
    const dotIndex = base.lastIndexOf('.');
    if (dotIndex > 0 && dotIndex < base.length - 1) {
      const ext = base.slice(dotIndex + 1).toLowerCase();
      if (ext === 'pdf') return 'PDF';
      if (ext === 'docx' || ext === 'doc') return 'DOCX';
      if (ext === 'md' || ext === 'markdown') return 'MD';
      if (ext === 'txt' || ext === 'text') return 'TXT';
      if (/^[a-z0-9]{1,8}$/.test(ext)) return ext.toUpperCase();
    }
  }
  const mime = (src.detected_mime || src.declared_mime || '').toLowerCase();
  if (mime.includes('pdf')) return 'PDF';
  if (mime.includes('wordprocessingml') || mime.includes('msword')) return 'DOCX';
  if (mime.includes('markdown')) return 'MD';
  if (mime.includes('text/plain')) return 'TXT';
  return src.source_kind === 'pasted_text' ? 'NOTE' : 'FILE';
}

const SEVEN_DAYS_MS = 7 * 24 * 60 * 60 * 1000;

export function formatDraftExpiryUtc(draft: IngestDraftDTO): string | null {
  let expiryMs = Number.NaN;
  if (draft.expires_at) {
    expiryMs = Date.parse(draft.expires_at);
  }
  if (Number.isNaN(expiryMs) && draft.created_at) {
    const createdMs = Date.parse(draft.created_at);
    if (!Number.isNaN(createdMs)) {
      expiryMs = createdMs + SEVEN_DAYS_MS;
    }
  }
  if (Number.isNaN(expiryMs)) {
    return null;
  }
  const formatted = new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(new Date(expiryMs));
  return `${formatted} UTC`;
}

export function formatVerificationLabel(status?: string): string {
  switch ((status || '').toUpperCase()) {
    case 'SUPPORTED':
      return 'Supported';
    case 'PARTIALLY_SUPPORTED':
      return 'Partially supported';
    case 'UNSUPPORTED':
    case 'NOT_SUPPORTED':
      return 'Unsupported';
    case 'CONTRADICTED':
      return 'Contradicted';
    case 'PENDING':
    case 'UNVERIFIED':
      return 'Unverified';
    default:
      return status ? status.replace(/_/g, ' ').toLowerCase() : 'Needs review';
  }
}

export function formatExtractionWarningIssue(issue: unknown): string {
  if (typeof issue === 'string') return issue;
  if (issue && typeof issue === 'object') {
    const maybeMsg = (issue as { message?: unknown; reason?: unknown; code?: unknown }).message;
    if (typeof maybeMsg === 'string' && maybeMsg.trim()) return maybeMsg;
    const maybeReason = (issue as { reason?: unknown }).reason;
    if (typeof maybeReason === 'string' && maybeReason.trim()) return maybeReason;
    const maybeCode = (issue as { code?: unknown }).code;
    if (typeof maybeCode === 'string' && maybeCode.trim()) return maybeCode;
  }
  return String(issue);
}

export function getWarningBadgeLabel(warning: ExtractionWarningDTO): string {
  if (warning.verification_status) {
    return formatVerificationLabel(warning.verification_status);
  }
  return warning.type.replace(/_/g, ' ').toLowerCase();
}

export function getSourceStateBadgeClasses(tone: SourceStateTone): string {
  switch (tone) {
    case 'positive':
      return 'bg-[rgba(76,195,138,0.14)] text-[var(--semantic-positive,#4CC38A)] border-[rgba(76,195,138,0.3)]';
    case 'info':
      return 'bg-[rgba(75,131,242,0.14)] text-[var(--accent-ring,#7CA6F8)] border-[rgba(124,166,248,0.35)]';
    case 'warning':
      return 'bg-amber-500/12 text-amber-300 border-amber-500/35';
    case 'negative':
      return 'bg-[rgba(229,72,77,0.12)] text-[var(--semantic-negative-text,#ff8a8d)] border-[rgba(229,72,77,0.35)]';
    case 'neutral':
    default:
      return 'bg-[var(--bg-raised,#232325)] text-[var(--text-secondary,#A1A1A6)] border-[var(--border-hairline,rgba(237,237,237,0.08))]';
  }
}

export function formatUnitDateLabel(value?: string | null): string | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  if (Number.isNaN(parsed)) return value;
  return new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(new Date(parsed));
}

export function formatConflictDateLabel(value?: string | null): string | null {
  if (!value) return null;
  const parsed = Date.parse(value);
  if (Number.isNaN(parsed)) return value;
  return new Intl.DateTimeFormat('en-US', {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
    timeZone: 'UTC',
  }).format(new Date(parsed));
}

export function formatEpistemicStatus(status?: string | null): string {
  if (!status) return 'Unknown';
  return status.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

export function getInitialTags(draft: IngestDraftDTO): string[] {
  const source = draft.tags ?? draft.suggested_tags ?? [];
  return Array.from(new Set(source.map((t) => t.trim()).filter(Boolean)));
}
