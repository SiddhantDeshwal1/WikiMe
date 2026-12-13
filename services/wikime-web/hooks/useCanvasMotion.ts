'use client';

import { useRef } from 'react';

/**
 * Provides the ref for the main workspace canvas.
 * Sidebar width animates frame-by-frame via motion.aside, so flex-1 tracks width natively without FLIP translation jitter.
 */
export function useCanvasMotion(expanded?: boolean) {
  void expanded;
  return useRef<HTMLElement>(null);
}
