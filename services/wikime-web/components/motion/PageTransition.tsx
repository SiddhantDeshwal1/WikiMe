'use client';

import React from 'react';
import { cn } from '@/lib/utils';

export interface PageTransitionProps {
  children: React.ReactNode;
  className?: string;
}

/** Applies the GPU-composited route entry transition without restricting height or scroll. */
export function PageTransition({ children, className }: PageTransitionProps) {
  return <div className={cn('wm-page-enter', className)}>{children}</div>;
}

export default PageTransition;
