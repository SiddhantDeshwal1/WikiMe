import React from 'react';
import { cn } from '@/lib/utils';

export interface WikiMeMarkProps {
  size?: number;
  className?: string;
}

/**
 * Flat geometric stacked index-card mark representing WikiMe's archival memory layer.
 */
export function WikiMeMark({ size = 20, className }: WikiMeMarkProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={cn('shrink-0', className)}
      aria-hidden="true"
    >
      <rect x="4" y="7" width="16" height="13" rx="2" />
      <path d="M7 7V5a1 1 0 0 1 1-1h8a1 1 0 0 1 1 1v2" />
      <path d="M8 12h8" />
      <path d="M8 15.5h5" />
    </svg>
  );
}

export default WikiMeMark;
