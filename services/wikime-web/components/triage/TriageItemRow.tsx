'use client';

import React from 'react';
import { ExternalLink, AlertTriangle, ShieldAlert, Clock, AlertCircle, RotateCcw, Wrench } from 'lucide-react';
import { cn } from '@/lib/utils';
import type { DeadReportDTO } from '@/lib/dtos';

export interface TriageItemRowProps {
  item: DeadReportDTO;
  onResolve: (item: DeadReportDTO) => void;
}

/**
 * Renders an error badge based on error code:
 * - HTTP_403_BOT_BLOCK in amber
 * - HTTP_429 in orange
 * - HTTP_404 in red
 */
function renderErrorCodeBadge(errorCode: string) {
  const code = errorCode.toUpperCase();

  if (code.includes('403') || code.includes('BOT_BLOCK')) {
    return (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-mono font-medium bg-amber-500/10 text-amber-400 border border-amber-500/30">
        <ShieldAlert className="w-3 h-3 text-amber-400" />
        <span>HTTP_403_BOT_BLOCK</span>
      </span>
    );
  }

  if (code.includes('429')) {
    return (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-mono font-medium bg-orange-500/10 text-orange-400 border border-orange-500/30">
        <Clock className="w-3 h-3 text-orange-400" />
        <span>HTTP_429</span>
      </span>
    );
  }

  if (code.includes('404')) {
    return (
      <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-mono font-medium bg-rose-500/10 text-rose-400 border border-rose-500/30">
        <AlertCircle className="w-3 h-3 text-rose-400" />
        <span>HTTP_404</span>
      </span>
    );
  }

  return (
    <span className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full text-[11px] font-mono font-medium bg-red-500/10 text-red-400 border border-red-500/30">
      <AlertTriangle className="w-3 h-3 text-red-400" />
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
 *   - Error code badge (HTTP_403_BOT_BLOCK in amber, HTTP_429 in orange, HTTP_404 in red)
 *   - Failure timestamp & retry attempts
 *   - "Resolve" button opening ManualPasteModal
 */
export function TriageItemRow({ item, onResolve }: TriageItemRowProps) {
  let hostname = '';
  try {
    hostname = new URL(item.source_url).hostname;
  } catch {
    hostname = 'unknown-host';
  }

  return (
    <tr className="group border-b border-[#1A1A1A] hover:bg-[#111111] transition-colors">
      {/* Source URL Column */}
      <td className="py-4 px-4 align-top max-w-[340px] sm:max-w-[420px]">
        <div className="space-y-1">
          <div className="flex items-center gap-2">
            <span className="text-[11px] font-medium text-[#777777] uppercase tracking-wider">
              {hostname}
            </span>
            <a
              href={item.source_url}
              target="_blank"
              rel="noopener noreferrer"
              className="text-[#666666] hover:text-[#63A8F8] transition-colors"
              title="Open source URL in new tab"
            >
              <ExternalLink className="w-3 h-3" />
            </a>
          </div>
          <p
            className="font-mono text-xs text-[#EDEDED] truncate"
            title={item.source_url}
          >
            {item.source_url}
          </p>
          <p className="text-[11px] text-[#7A7A7A] line-clamp-1">
            {item.error_message}
          </p>
        </div>
      </td>

      {/* Error Code Badge */}
      <td className="py-4 px-4 align-top whitespace-nowrap">
        {renderErrorCodeBadge(item.error_code)}
      </td>

      {/* Diagnostic Metadata (Timestamp & Retries) */}
      <td className="py-4 px-4 align-top whitespace-nowrap text-xs text-[#999999]">
        <div className="space-y-1">
          <div className="flex items-center gap-1.5 text-[#B4B4B4]">
            <Clock className="w-3 h-3 text-[#666666]" />
            <span>{formatRelativeTime(item.failed_at)}</span>
          </div>
          <div className="flex items-center gap-1.5 text-[11px] text-[#777777]">
            <RotateCcw className="w-3 h-3 text-[#555555]" />
            <span>{item.retry_count} {item.retry_count === 1 ? 'attempt' : 'attempts'}</span>
          </div>
        </div>
      </td>

      {/* Action: Resolve Button */}
      <td className="py-4 px-4 align-top whitespace-nowrap text-right">
        <button
          type="button"
          onClick={() => onResolve(item)}
          className={cn(
            'inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium',
            'bg-[#181818] hover:bg-[#222222] text-[#EDEDED] border border-[#2D2D2D] hover:border-[#63A8F8]/50',
            'transition-all duration-150 cursor-pointer active:scale-95 shadow-sm'
          )}
        >
          <Wrench className="w-3 h-3 text-[#63A8F8]" />
          <span>Resolve</span>
        </button>
      </td>
    </tr>
  );
}
