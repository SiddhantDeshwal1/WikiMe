'use client';

import React, { useEffect, useMemo, useState } from 'react';
import { useAuthStore } from '@/stores/authStore';
import { getPersonalizedHeroLines, resolveHeroFirstName } from './heroTemplates';

export interface HeroProps {
  className?: string;
}

type TypewriterPhase = 'typing' | 'holding' | 'deleting' | 'pause';

const TYPING_CHAR_MS = 42;
const HOLDING_MS = 2400;
const DELETING_CHAR_MS = 20;
const PAUSE_BETWEEN_MS = 260;

function pickNextLineIndex(currentIndex: number, total: number): number {
  if (total <= 1) return 0;
  if (total === 2) return currentIndex === 0 ? 1 : 0;
  let candidate = currentIndex;
  while (candidate === currentIndex) {
    candidate = 1 + Math.floor(Math.random() * (total - 1));
  }
  return candidate;
}

export function Hero({ className = '' }: HeroProps) {
  const displayName = useAuthStore((s) => s.displayName);
  const email = useAuthStore((s) => s.email);

  const firstName = useMemo(() => resolveHeroFirstName(displayName, email), [displayName, email]);
  const lines = useMemo(() => getPersonalizedHeroLines(firstName), [firstName]);
  const accessibleFallback = lines[0];

  const [reducedMotion, setReducedMotion] = useState(false);
  const [isTabVisible, setIsTabVisible] = useState(true);
  const [lineIndex, setLineIndex] = useState(0);
  const [charCount, setCharCount] = useState(0);
  const [phase, setPhase] = useState<TypewriterPhase>('typing');

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return;
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    setReducedMotion(mq.matches);

    const handleChange = (event: MediaQueryListEvent) => {
      setReducedMotion(event.matches);
    };
    mq.addEventListener('change', handleChange);
    return () => {
      mq.removeEventListener('change', handleChange);
    };
  }, []);

  useEffect(() => {
    if (typeof document === 'undefined') return;
    const syncVisibility = () => {
      setIsTabVisible(document.visibilityState === 'visible');
    };
    syncVisibility();
    document.addEventListener('visibilitychange', syncVisibility);
    return () => {
      document.removeEventListener('visibilitychange', syncVisibility);
    };
  }, []);

  // Reset cleanly to personalized line 0 if resolved firstName changes
  useEffect(() => {
    setLineIndex(0);
    setCharCount(0);
    setPhase('typing');
  }, [firstName]);

  useEffect(() => {
    if (reducedMotion || !isTabVisible) {
      return;
    }

    const activeLine = lines[lineIndex] ?? accessibleFallback;
    let timerId: number | undefined;

    if (phase === 'typing') {
      if (charCount < activeLine.length) {
        timerId = window.setTimeout(() => {
          setCharCount((prev) => prev + 1);
        }, TYPING_CHAR_MS);
      } else {
        timerId = window.setTimeout(() => {
          setPhase('holding');
        }, 0);
      }
    } else if (phase === 'holding') {
      timerId = window.setTimeout(() => {
        setPhase('deleting');
      }, HOLDING_MS);
    } else if (phase === 'deleting') {
      if (charCount > 0) {
        timerId = window.setTimeout(() => {
          setCharCount((prev) => Math.max(0, prev - 1));
        }, DELETING_CHAR_MS);
      } else {
        timerId = window.setTimeout(() => {
          setPhase('pause');
        }, 0);
      }
    } else if (phase === 'pause') {
      timerId = window.setTimeout(() => {
        setLineIndex((prev) => pickNextLineIndex(prev, lines.length));
        setCharCount(0);
        setPhase('typing');
      }, PAUSE_BETWEEN_MS);
    }

    return () => {
      if (timerId !== undefined) {
        window.clearTimeout(timerId);
      }
    };
  }, [accessibleFallback, charCount, isTabVisible, lineIndex, lines, phase, reducedMotion]);

  const currentLine = lines[lineIndex] ?? accessibleFallback;
  const displayedText = reducedMotion ? accessibleFallback : currentLine.slice(0, charCount);

  return (
    <header className={`w-full max-w-[720px] mx-auto text-center ${className}`}>
      <h1 className="font-sans text-[34px] sm:text-[42px] leading-[1.12] font-semibold text-[var(--gx-hero)] tracking-[-0.02em] min-h-[3.25rem] sm:min-h-[3.75rem]">
        <span className="sr-only">{accessibleFallback}</span>
        <span aria-hidden="true">
          {displayedText}
          {!reducedMotion && (
            <span
              data-paused={!isTabVisible ? 'true' : 'false'}
              className="wm-caret-blink inline-block w-[2px] h-[0.88em] ml-[2px] align-[-0.1em] rounded-full bg-[var(--gx-hero)]"
            />
          )}
        </span>
      </h1>
      <p className="mt-3 text-[15px] leading-6 text-[var(--gx-hero-sub)]">
        Ask across your notes, links, and transcripts — every answer cites its source.
      </p>
    </header>
  );
}

export default Hero;
