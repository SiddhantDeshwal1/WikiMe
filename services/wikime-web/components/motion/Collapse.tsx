'use client';

import type { ReactNode } from 'react';

/** Grid interpolates intrinsic height; inert prevents focus into collapsed content. */
export function Collapse({ open, children }: { open: boolean; children: ReactNode }) {
  return (
    <div className="wm-collapse" data-open={open} inert={!open} aria-hidden={!open}>
      <div className="min-h-0 overflow-hidden">{children}</div>
    </div>
  );
}
