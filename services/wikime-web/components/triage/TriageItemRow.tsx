'use client';

import React from 'react';
import { ExternalLink, Clock, RotateCcw, Wrench } from 'lucide-react';
import { cn } from '@/lib/utils';
import type { DeadReportDTO } from '@/lib/dtos';

export interface TriageItemRowProps {
  item: DeadReportDTO;
  onResolve: (item: DeadReportDTO) => void;
}

/**
 * Renders a compact semantic status tag based on error code:
 * - 403 Bot block in electric blue accent (--accent-ring)
 * - 429 Rate limit in electric blue accent (--accent-ring)
 * - 404 Not found in negative red (--semantic-negative)
 */
function renderErrorCodeBadge(errorCode: string) {
  const code = errorCode.toUpperCase();

  if (code.includes('403') || code.includes('BOT_BLOCK')) {
    return (
      <span className="inline-flex items-center rounded-md px-2 py-0.5 text-xs font-mono tabular-nums bg-[var(--accent-soft)] text-[var(--accent-ring)] border border-[var(--accent-border)]">
        403 Bot block
      </span>
    );
  }

  if (code.includes('429')) {
    return (
      <span className="inline-flex items-center rounded-md px-2 py-0.5 text-xs font-mono tabular-nums bg-[var(--accent-soft)] text-[var(--accent-ring)] border border-[var(--accent-border)]">
        429 Rate limit
      </span>
    );
  }

  if (code.includes('404')) {
    return (
      <span className="inline-flex items-center rounded-md px-2 py-0.5 text-xs font-mono tabular-nums bg-[var(--semantic-negative-soft)] text-[var(--semantic-negative)] border border-[var(--semantic-negative-border)]">
        404 Not found
      </span>
    );
  }

  return (
    <span className="inline-flex items-center rounded-md px-2 py-0.5 text-xs font-mono tabular-nums bg-[var(--semantic-negative-soft)] text-[var(--semantic-negative)] border border-[var(--semantic-negative-border)]">
      {errorCode}
    </span>
  );
}

function formatRelativeTime(isoString: string): string {
  try {
    const diffMs = Date.now() - new Date(isoString).getTime();
    const diffMinutes = Math.floor(diffMs / (1000 * 60));
    if (diffMinutes < 1) return 'Just now';
    if (diffMinutes < 60) return `${diffMinutes}m ago`;
    const diffHours = Math.floor(diffMinutes / 60);
    if (diffHours < 24) return `${diffHours}h ago`;
    const diffDays = Math.floor(diffHours / 24);
    return `${diffDays}d ago`;
  } catch {
    return isoString;
  }
}

/**
 * TriageItemRow
 *
 * Specifications:
 * - Renders single dead-letter scrape item:
 *   - Source URL (monospace, truncated, external link)
 *   - Semantic error status tag (403 Bot block, 429 Rate limit, 404 Not found)
 *   - Failure timestamp & retry attempts
 *   - "Resolve" button opening ManualPasteModal
 */
export function TriageItemRow({ item, onResolve }: TriageItemRowProps) {
  let hostname = '';
  try {
    hostname = new URL(item.source_url).hostname.toLowerCase();
  } catch {
    hostname = 'unknown-host';
  }

  return (
    <tr className="group hover:bg-[var(--bg-raised)]/60 transition-[background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]">
      {/* Source URL Column */}
      <td className="py-4 px-4 align-top max-w-md">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <span className="text-xs font-mono text-[var(--text-muted)]">{hostname}</span>
            <a
              href={item.source_url}
              target="_blank"
              rel="noopener noreferrer"
              className="rounded text-[var(--text-muted)] hover:text-[var(--text-primary)] transition-[color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
              title="Open source URL in new tab"
              aria-label={`Open ${hostname} in new tab`}
            >
              <ExternalLink className="w-4 h-4" strokeWidth={1.5} />
            </a>
          </div>
          <p
            className="font-mono text-xs text-[var(--text-primary)] truncate"
            title={item.source_url}
          >
            {item.source_url}
          </p>
          <p className="text-xs text-[var(--text-secondary)] line-clamp-1">{item.error_message}</p>
        </div>
      </td>

      {/* Error Status Tag */}
      <td className="py-4 px-4 align-top whitespace-nowrap">
        {renderErrorCodeBadge(item.error_code)}
      </td>

      {/* Diagnostic Metadata (Timestamp & Retries) */}
      <td className="py-4 px-4 align-top whitespace-nowrap text-xs">
        <div className="space-y-1">
          <div className="flex items-center gap-1.5 text-[var(--text-secondary)]">
            <Clock className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
            <span className="tabular-nums">{formatRelativeTime(item.failed_at)}</span>
          </div>
          <div className="flex items-center gap-1.5 text-[var(--text-muted)]">
            <RotateCcw className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
            <span className="tabular-nums">
              {item.retry_count} {item.retry_count === 1 ? 'attempt' : 'attempts'}
            </span>
          </div>
        </div>
      </td>

      {/* Action: Resolve Button */}
      <td className="py-4 px-4 align-top whitespace-nowrap text-right">
        <button
          type="button"
          onClick={() => onResolve(item)}
          className={cn(
            'inline-flex items-center gap-1.5 h-8 px-3 rounded-lg text-xs font-medium cursor-pointer',
            'bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] text-[var(--text-primary)] border border-[var(--border-hairline)]',
            'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)]',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
          )}
        >
          <Wrench className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={1.5} />
          <span>Resolve</span>
        </button>
      </td>
    </tr>
  );
}
