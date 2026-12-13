'use client';

import React from 'react';
import { ExternalLink, Clock, RotateCcw } from 'lucide-react';
import { cn } from '@/lib/utils';
import type { DeadReportDTO } from '@/lib/dtos';

export interface TriageItemRowProps {
  item: DeadReportDTO;
  onResolve: (item: DeadReportDTO) => void;
}

/**
 * Renders a quiet 12px monospace status indicator paired with a 6px dot:
 * - 403 Bot block / 429 Rate limit in muted neutral (--text-muted dot, --text-secondary text)
 * - 404 Not found / unknown errors in negative red (--semantic-negative)
 */
function renderErrorCodeBadge(errorCode: string) {
  const code = errorCode.toUpperCase();

  if (code.includes('403') || code.includes('BOT_BLOCK')) {
    return (
      <span className="inline-flex items-center gap-2 text-xs font-sans tabular-nums text-[var(--text-secondary)]">
        <span
          className="w-1.5 h-1.5 rounded-full shrink-0 bg-[var(--text-muted)]"
          aria-hidden="true"
        />
        <span>403 Bot block</span>
      </span>
    );
  }

  if (code.includes('429')) {
    return (
      <span className="inline-flex items-center gap-2 text-xs font-sans tabular-nums text-[var(--text-secondary)]">
        <span
          className="w-1.5 h-1.5 rounded-full shrink-0 bg-[var(--text-muted)]"
          aria-hidden="true"
        />
        <span>429 Rate limit</span>
      </span>
    );
  }

  if (code.includes('404')) {
    return (
      <span className="inline-flex items-center gap-2 text-xs font-sans tabular-nums text-[var(--semantic-negative)]">
        <span
          className="w-1.5 h-1.5 rounded-full shrink-0 bg-[var(--semantic-negative)]"
          aria-hidden="true"
        />
        <span>404 Not found</span>
      </span>
    );
  }

  return (
    <span className="inline-flex items-center gap-2 text-xs font-sans tabular-nums text-[var(--semantic-negative)]">
      <span
        className="w-1.5 h-1.5 rounded-full shrink-0 bg-[var(--semantic-negative)]"
        aria-hidden="true"
      />
      <span>{errorCode}</span>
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
    <tr className="group hover:bg-[var(--bg-raised)]/60 transition-[background-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none">
      {/* Source URL Column */}
      <td className="py-4 px-4 align-top max-w-md">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <span className="text-xs font-sans tabular-nums text-[var(--text-muted)]">
              {hostname}
            </span>
            <a
              href={item.source_url}
              target="_blank"
              rel="noopener noreferrer"
              className="rounded text-[var(--text-muted)] hover:text-[var(--text-primary)] transition-[color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]"
              title="Open source URL in new tab"
              aria-label={`Open ${hostname} in new tab`}
            >
              <ExternalLink className="w-4 h-4" strokeWidth={2} />
            </a>
          </div>
          <p
            className="font-sans tabular-nums text-xs text-[var(--text-primary)] truncate"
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
          <div className="flex items-center gap-2 text-[var(--text-secondary)]">
            <Clock className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={2} />
            <span className="tabular-nums">{formatRelativeTime(item.failed_at)}</span>
          </div>
          <div className="flex items-center gap-2 text-[var(--text-muted)]">
            <RotateCcw className="w-4 h-4 text-[var(--text-muted)]" strokeWidth={2} />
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
            'inline-flex items-center justify-center h-8 px-3 rounded-lg text-xs font-medium cursor-pointer',
            'bg-[var(--bg-raised)] hover:bg-[var(--bg-hover)] text-[var(--text-primary)]',
            'border border-[var(--border-hairline)] hover:border-[var(--border-strong)]',
            'transition-[color,background-color,border-color] duration-150 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-ring)]',
          )}
        >
          Resolve
        </button>
      </td>
    </tr>
  );
}
