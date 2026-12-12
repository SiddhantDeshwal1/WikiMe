'use client';

import React, { useEffect, useRef, useState } from 'react';
import { cn } from '@/lib/utils';

interface ParticleSpec {
  px: string;
  py: string;
  pr: string;
  delay: string;
  tone: 'positive' | 'accent';
}

const PARTICLES: readonly ParticleSpec[] = [
  { px: '-18px', py: '-14px', pr: '-25deg', delay: '0ms', tone: 'positive' },
  { px: '0px', py: '-20px', pr: '10deg', delay: '20ms', tone: 'accent' },
  { px: '18px', py: '-14px', pr: '28deg', delay: '10ms', tone: 'positive' },
  { px: '22px', py: '2px', pr: '45deg', delay: '30ms', tone: 'accent' },
  { px: '15px', py: '16px', pr: '-18deg', delay: '15ms', tone: 'positive' },
  { px: '-1px', py: '20px', pr: '15deg', delay: '25ms', tone: 'accent' },
  { px: '-16px', py: '15px', pr: '-32deg', delay: '10ms', tone: 'positive' },
  { px: '-22px', py: '0px', pr: '22deg', delay: '20ms', tone: 'accent' },
];

const BURST_LIFETIME_MS = 600;

export interface CompletionBurstProps {
  active: boolean;
  className?: string;
}

/**
 * Renders 8 GPU-composited particle dots around its parent trigger/badge when `active` becomes true.
 * Hidden automatically under `prefers-reduced-motion: reduce`.
 */
export function CompletionBurst({ active, className }: CompletionBurstProps) {
  const [burstId, setBurstId] = useState(() => (active ? 1 : 0));
  const [visible, setVisible] = useState(active);
  const prevActiveRef = useRef(active);

  useEffect(() => {
    const wasActive = prevActiveRef.current;
    prevActiveRef.current = active;

    if (active && !wasActive) {
      setBurstId((prev) => prev + 1);
      setVisible(true);
    } else if (!active) {
      setVisible(false);
    }
  }, [active]);

  useEffect(() => {
    if (!visible) return;
    const timer = setTimeout(() => {
      setVisible(false);
    }, BURST_LIFETIME_MS);
    return () => clearTimeout(timer);
  }, [visible, burstId]);

  if (!visible) {
    return null;
  }

  return (
    <span
      key={burstId}
      aria-hidden="true"
      data-testid="completion-burst"
      className={cn(
        'pointer-events-none absolute inset-0 flex items-center justify-center overflow-visible motion-reduce:hidden',
        className,
      )}
    >
      {PARTICLES.map((particle, idx) => (
        <span
          key={idx}
          style={
            {
              '--px': particle.px,
              '--py': particle.py,
              '--pr': particle.pr,
              animationDelay: particle.delay,
            } as React.CSSProperties
          }
          className={cn(
            'wm-particle-dot absolute h-1.5 w-1.5 rounded-full',
            particle.tone === 'positive'
              ? 'bg-[var(--semantic-positive,#4CC38A)]'
              : 'bg-[var(--accent-ring,#7CA6F8)]',
          )}
        />
      ))}
    </span>
  );
}

export default CompletionBurst;
