'use client';

import * as React from 'react';
import { AnimatePresence, motion, useReducedMotion } from 'motion/react';
import { cn } from '@/lib/utils';
import { SPRING_LAYOUT } from './ease';

export interface SharedLayoutBgProps {
  show: boolean;
  layoutId: string;
  className?: string;
}

/**
 * Shared-layout pill background for smooth hover, focus, and active highlights across menu items.
 */
export function SharedLayoutBg({ show, layoutId, className }: SharedLayoutBgProps) {
  const shouldReduceMotion = useReducedMotion();

  return (
    <AnimatePresence initial={false}>
      {show ? (
        <motion.span
          aria-hidden="true"
          layoutId={shouldReduceMotion ? undefined : layoutId}
          initial={shouldReduceMotion ? false : { opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={shouldReduceMotion ? { duration: 0.01 } : SPRING_LAYOUT}
          className={cn(
            'pointer-events-none absolute inset-0 rounded-lg bg-[var(--gx-pill,var(--muted))]',
            className,
          )}
        />
      ) : null}
    </AnimatePresence>
  );
}
